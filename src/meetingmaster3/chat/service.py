"""Ask AI about one meeting, as an app service (``app.state.chat``; Phase 16b, ADR-0057, R34).

The model is New meeting's default (``llm.default_backend`` and that backend's
``default_model``), read at each question: never the model that wrote the note and never the
Ask-AI page's ``ask.*`` defaults. Cloud use needs the note-writing consent: the backend's
remembered ``consent_remembered``, or a per-chat tick that names that backend (if the default
backend changes, the tick no longer counts). Consent is checked before the task starts, so a
refused question sends nothing.

Each question is a :class:`~meetingmaster3.review.progress.LongTask` in the chat's own registry
(one running per meeting; template switches and regenerations have theirs). It reads the note
and companion transcript from disk, plans the prompt (:mod:`meetingmaster3.chat.context`), holds
the shared GPU gate for a local model, streams the answer into the task (the page polls the
partial text) and saves the question and the answer together when it is finished.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from meetingmaster3.ask.pipeline import Gate
from meetingmaster3.chat import context as ctx
from meetingmaster3.chat.prompts import Facts
from meetingmaster3.chat.store import ChatMessage, ChatStore
from meetingmaster3.config.settings import BackendConfig, Settings
from meetingmaster3.errors import MM3Error
from meetingmaster3.llm.base import GenerateRequest, LLMBackend
from meetingmaster3.llm.budget import usable_tokens, window_for
from meetingmaster3.llm.consent import enforce_consent, requires_consent
from meetingmaster3.markdown.frontmatter import FrontmatterError, split_frontmatter
from meetingmaster3.markdown.note_parser import parse_note
from meetingmaster3.review.progress import LongTask, TaskRegistry, TaskState
from meetingmaster3.storage.db import Database
from meetingmaster3.templates.assembler import transcript_turns
from meetingmaster3.templates.regenerate import find_companion
from meetingmaster3.vault.io import read_text

log = logging.getLogger(__name__)

E_CHAT_NO_MODEL = "E_CHAT_NO_MODEL"
E_CHAT_RUNNING = "E_CHAT_RUNNING"
E_CHAT_EMPTY = "E_CHAT_EMPTY"
E_CHAT_EMPTY_QUESTION = "E_CHAT_EMPTY_QUESTION"
MAX_QUESTION_CHARS = 2000
ANSWER_MAX_TOKENS = 1500
CONTEXT_MARGIN = 0.10
"""Kept free inside ``num_ctx`` over the estimated prompt (as in note generation, ADR-0043)."""
HISTORY_ROOM = 2048
"""Room for follow-ups kept in a local chat's ``num_ctx``, so it is set once per chat."""
MIN_NUM_CTX = 4096
NUM_CTX_STEP = 2048
REQUEST_TIMEOUT_S = 600.0
TEMPERATURE = 0.2
WAITING = "Waiting for the meeting being processed to finish"
WRITING = "Writing the answer"
READING = "Reading the meeting"
_COMMENT_LINE = re.compile(r"^[ \t]*<!--.*?-->[ \t]*\n?", re.MULTILINE)
_THINK_OPEN = re.compile(r"<(think|thinking|reasoning)>.*?(?:</\1>|\Z)", re.S | re.I)


@dataclass(frozen=True)
class Choice:
    """The backend and model that answer: New meeting's default."""

    name: str
    backend: LLMBackend
    model: str
    config: BackendConfig | None

    @property
    def is_local(self) -> bool:
        return self.backend.is_local

    @property
    def remembered(self) -> bool:
        return bool(self.config and self.config.consent_remembered)

    @property
    def needs_consent(self) -> bool:
        return requires_consent(self.backend) and not self.remembered


def read_meeting(path: Path) -> ctx.MeetingText:
    """The note and its companion transcript as they are on disk now."""
    text = read_text(path)
    try:
        _, body = split_frontmatter(text.removeprefix("\ufeff"))
    except FrontmatterError:
        body = text
    body = _COMMENT_LINE.sub("", body)
    try:
        parsed = parse_note(text)
    except MM3Error:
        parsed = None
    title = path.name.removesuffix(".md")
    if parsed is None:
        return ctx.MeetingText(Facts(title=title), body, None, timed=False)
    meta = parsed.note.meta
    found = find_companion(path, parsed)
    if found is None:
        facts = Facts(title=meta.title, date=meta.date, participants=tuple(meta.participants))
        return ctx.MeetingText(facts, body, None, timed=False)
    transcript = found[1].doc.named()
    speakers = tuple(dict.fromkeys(s.speaker_name for s in transcript.segments if s.speaker_name))
    facts = Facts(
        title=meta.title,
        date=meta.date,
        participants=tuple(meta.participants),
        speakers=speakers,
        diarized=transcript.diarized,
    )
    times = (
        frozenset(math.floor(max(s.start, 0.0)) for s in transcript.segments)
        if transcript.timed
        else frozenset()
    )
    return ctx.MeetingText(
        facts,
        body,
        tuple(transcript_turns(transcript)),
        timed=transcript.timed,
        times=times,
    )


def _round_up(value: float, step: int) -> int:
    return int(math.ceil(value / step) * step)


def strip_reasoning(text: str) -> str:
    return _THINK_OPEN.sub("", text)


class ChatService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        config: Callable[[str], BackendConfig],
        names: Callable[[], list[str]],
        lookup: Callable[[str], LLMBackend],
        gate: Gate | None = None,
    ) -> None:
        self.settings = settings
        self.store = ChatStore(db)
        self._config = config
        self._names = names
        self._lookup = lookup
        self.gate = gate
        self.tasks = TaskRegistry()
        self._num_ctx: dict[tuple[str, str, str], int] = {}

    # -- choosing ------------------------------------------------------------------------

    def choose(self) -> Choice:
        """New meeting's default backend and model, as configured right now."""
        name = self.settings.llm.default_backend
        if name not in self._names():
            raise MM3Error(
                E_CHAT_NO_MODEL,
                f"The default backend '{name}' is not configured.",
                "Choose a default backend and model in Settings → Language models.",
                status_code=422,
            )
        cfg = self._config(name)
        backend = self._lookup(name)
        model = (cfg.default_model or "").strip()
        if not model and getattr(backend, "kind", "") == "fake":
            model = "fake-model"
        if not model:
            raise MM3Error(
                E_CHAT_NO_MODEL,
                f"No default model is set for '{name}'.",
                "Set the default model in Settings → Language models (it is also what New "
                "meeting uses).",
                status_code=422,
            )
        return Choice(name, backend, model, cfg)

    def describe(self) -> dict[str, Any]:
        """What the panel shows about the model. Makes no request to the provider."""
        try:
            choice = self.choose()
        except MM3Error as exc:
            return {
                "ok": False,
                "error": {"code": exc.code, "message": exc.message, "hint": exc.hint},
            }
        return {
            "ok": True,
            "backend": choice.name,
            "model": choice.model,
            "local": choice.is_local,
            "badge": "local" if choice.is_local else "cloud",
            "needs_consent": choice.needs_consent,
            "kind": getattr(choice.backend, "kind", ""),
        }

    # -- history -------------------------------------------------------------------------

    def messages(self, mm3_id: str) -> list[ChatMessage]:
        return self.store.messages(mm3_id)

    def clear(self, mm3_id: str) -> int:
        return self.store.clear(mm3_id)

    def clear_all(self) -> int:
        return self.store.clear_all()

    # -- running -------------------------------------------------------------------------

    def running(self, mm3_id: str) -> LongTask | None:
        task = self.tasks.for_note(mm3_id)
        return task if task is not None and task.state is TaskState.RUNNING else None

    def task(self, mm3_id: str, task_id: str) -> LongTask:
        task = self.tasks.get(task_id)
        if task is None or task.mm3_id != mm3_id:
            raise MM3Error(
                "E_TASK_NOT_FOUND",
                "That question is no longer running.",
                "It was cancelled, or the server was restarted. Ask it again.",
                status_code=404,
            )
        return task

    async def cancel(self, task: LongTask) -> None:
        await self.tasks.cancel(task)

    async def cancel_all(self) -> None:
        """Stop every running question (before deleting all chats, so none is saved after)."""
        for task in self.tasks.running():
            await self.tasks.cancel(task)

    def start(
        self,
        mm3_id: str,
        path: Path,
        question: str,
        *,
        cloud_consent: bool = False,
        consent_backend: str | None = None,
    ) -> LongTask:
        """Start answering. The model, consent and the one-question rule are checked here, so a
        refused question fails before anything is sent."""
        question = question.strip()
        if not question:
            raise MM3Error(E_CHAT_EMPTY_QUESTION, "Type a question first.", "", status_code=422)
        if len(question) > MAX_QUESTION_CHARS:
            raise MM3Error(
                "E_CHAT_QUESTION_TOO_LONG",
                f"The question is longer than {MAX_QUESTION_CHARS} characters.",
                "Shorten it, or ask it in parts.",
                status_code=422,
            )
        if self.running(mm3_id) is not None:
            raise MM3Error(
                E_CHAT_RUNNING,
                "A question about this meeting is already being answered.",
                "Wait for it to finish, or stop it.",
                status_code=409,
            )
        choice = self.choose()
        # The tick counts only for the backend it was given for (S6, ADR-0057).
        ticked = bool(cloud_consent) and consent_backend == choice.name
        enforce_consent(choice.backend, cloud_consent=ticked, remembered=choice.remembered)
        asked_at = dt.datetime.now(dt.UTC)

        async def work(task: LongTask) -> dict[str, Any]:
            return await self._answer(task, choice, mm3_id, path, question, asked_at)

        info = {
            "question": question,
            "backend": choice.name,
            "model": choice.model,
            "local": choice.is_local,
            "partial": "",
            "waiting": False,
        }
        task = self.tasks.start(mm3_id, "chat", work, info)
        task.message = READING
        return task

    async def _window(self, choice: Choice) -> int:
        window = await window_for(choice.backend, choice.model)
        if choice.is_local and self.settings.generation.max_context:
            window = min(window, self.settings.generation.max_context)
        return window

    def _gate(self, choice: Choice, task: LongTask) -> AbstractAsyncContextManager[None]:
        if self.gate is None or not choice.is_local:
            return nullcontext()
        busy = getattr(self.gate, "busy", None)
        if callable(busy) and busy():
            task.info["waiting"] = True
            task.message = WAITING
        return self.gate.hold()

    def _chat_num_ctx(
        self, mm3_id: str, choice: Choice, window: int, full_tokens: int
    ) -> int | None:
        """One context size per chat (meeting, backend, model), so a local Ollama does not
        reload the model between questions. ``None`` for a cloud backend (it has no such knob)."""
        if not choice.is_local:
            return None
        key = (mm3_id, choice.name, choice.model)
        if key not in self._num_ctx:
            need = (full_tokens + ANSWER_MAX_TOKENS + HISTORY_ROOM) * (1 + CONTEXT_MARGIN)
            self._num_ctx[key] = min(window, max(MIN_NUM_CTX, _round_up(need, NUM_CTX_STEP)))
        return self._num_ctx[key]

    async def _answer(
        self,
        task: LongTask,
        choice: Choice,
        mm3_id: str,
        path: Path,
        question: str,
        asked_at: dt.datetime,
    ) -> dict[str, Any]:
        meeting = await asyncio.to_thread(read_meeting, path)
        history = [
            ctx.ChatTurn(m.role, m.text) for m in await asyncio.to_thread(self.messages, mm3_id)
        ]
        previous = next((t.text for t in reversed(history) if t.role == "user"), None)
        window = await self._window(choice)
        full = ctx.plan_prompt(meeting, [], question, capacity=10**9)
        num_ctx = self._chat_num_ctx(mm3_id, choice, window, full.tokens)
        capacity = usable_tokens(window)
        if num_ctx is not None:
            capacity = min(capacity, int(num_ctx / (1 + CONTEXT_MARGIN)))
        capacity -= ANSWER_MAX_TOKENS
        plan = ctx.plan_prompt(meeting, history, question, capacity, previous)
        request = GenerateRequest(
            model=choice.model,
            system=plan.system,
            messages=plan.messages,
            temperature=TEMPERATURE,
            max_tokens=ANSWER_MAX_TOKENS,
            num_ctx=num_ctx,
            timeout=REQUEST_TIMEOUT_S,
            think=self.settings.generation.think,
        )
        pieces: list[str] = []
        async with self._gate(choice, task):
            task.info["waiting"] = False
            task.message = WRITING
            async for piece in choice.backend.stream(request):
                pieces.append(piece)
                task.info["partial"] = strip_reasoning("".join(pieces))
        valid = meeting.times if meeting.has_transcript else ctx.note_times(meeting.note)
        answer, dropped = ctx.clean_answer("".join(pieces), valid)
        if not answer:
            raise MM3Error(
                E_CHAT_EMPTY,
                f"{choice.model} returned no answer.",
                "Ask again. If it keeps happening, turn reasoning off for this model in the "
                "backend's settings, or choose another default model.",
            )
        coverage = plan.coverage.note(choice.model)
        if dropped:
            log.info("Meeting chat: dropped %d invented time(s) from an answer", dropped)
        log.info(
            "Meeting chat answered (backend=%s, model=%s, full=%s, parts=%d/%d)",
            choice.name,
            choice.model,
            plan.coverage.full,
            plan.coverage.parts,
            plan.coverage.total_parts,
        )
        q, a = await asyncio.to_thread(
            self.store.add_exchange,
            mm3_id,
            question,
            answer,
            backend=choice.name,
            model=choice.model,
            coverage=coverage,
            asked_at=asked_at,
        )
        return {"question": q, "answer": a, "dropped_times": dropped}
