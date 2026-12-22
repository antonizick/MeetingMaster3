"""Meeting chat service and history (Phase 16b, ADR-0057): model choice, consent, the GPU gate,
one question at a time, cancel, history and migration 6."""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from meetingmaster3.chat.service import WAITING, ChatService
from meetingmaster3.chat.store import ChatStore
from meetingmaster3.config.settings import BackendConfig, Settings
from meetingmaster3.errors import MM3Error
from meetingmaster3.llm.base import GenerateRequest
from meetingmaster3.llm.fake import FakeLLMBackend
from meetingmaster3.llm.registry import BackendRegistry
from meetingmaster3.review.progress import LongTask, TaskState
from meetingmaster3.storage.db import Database
from meetingmaster3.storage.migrations import MIGRATIONS, migrate

FIXTURES = Path(__file__).parents[2] / "fixtures" / "notes"
NOTE = "2026-10-11 - Product Sync.md"
COMPANION = "2026-10-11 - Product Sync.transcript.md"
MM3 = "3f2b8c1e-7d4a-4e9b-a6c2-5b1d0e8f9a71"


@pytest.fixture
def note(tmp_path: Path) -> Path:
    folder = tmp_path / "vault" / "Meetings"
    folder.mkdir(parents=True)
    for name in (NOTE, COMPANION):
        shutil.copyfile(FIXTURES / name, folder / name)
    return folder / NOTE


@pytest.fixture
def db(tmp_path: Path) -> Database:
    return Database.open(tmp_path / "mm3.db")


class Gate:
    def __init__(self) -> None:
        self.is_busy = False
        self.holds = 0
        self.release = asyncio.Event()
        self.release.set()

    def busy(self) -> bool:
        return self.is_busy

    @asynccontextmanager
    async def hold(self) -> AsyncIterator[None]:
        await self.release.wait()
        self.holds += 1
        yield


def make(
    db: Database,
    backend: FakeLLMBackend,
    *,
    default: str = "ollama",
    gate: Gate | None = None,
    **cfg: object,
) -> tuple[ChatService, Settings]:
    settings = Settings()
    settings.llm.default_backend = default
    if default == "ollama":
        settings.llm.backends["ollama"] = BackendConfig(kind="ollama", default_model="qwen3:8b")
    else:
        settings.llm.backends[default] = BackendConfig(
            kind="openrouter", api_key="sk-test", default_model="vendor/model", **cfg
        )
    # Decoys: the Ask-AI page's own default must play no part.
    settings.llm.backends["askcloud"] = BackendConfig(
        kind="openrouter", api_key="sk-x", default_model="ask/model", ask_consent_remembered=True
    )
    settings.ask.default_backend = "askcloud"
    settings.ask.default_model = "ask/model"
    registry = BackendRegistry(settings)
    return ChatService(
        settings, db, registry.config, registry.names, lambda _n: backend, gate
    ), settings


async def done(task: LongTask) -> LongTask:
    assert task.runner is not None
    await task.runner
    return task


async def test_answers_from_the_meeting_and_saves_the_exchange(db: Database, note: Path) -> None:
    backend = FakeLLMBackend(window=32_000)
    service, _ = make(db, backend)
    task = await done(service.start(MM3, note, "Who will add the funnel events?"))
    assert task.state is TaskState.DONE, task.error
    answer = task.result["answer"]
    assert "Bob Okafor" in answer.text and "[00:08]" in answer.text
    assert answer.model == "qwen3:8b" and answer.backend == "ollama"
    assert answer.coverage is None
    assert task.info["partial"]  # the text streamed into the task as it was written
    saved = service.messages(MM3)
    assert [(m.role, m.text) for m in saved] == [
        ("user", "Who will add the funnel events?"),
        ("assistant", answer.text),
    ]
    req = backend.calls[0]
    assert req.model == "qwen3:8b" and req.system and "<meeting>" in req.system
    assert req.think is False  # generation.think


async def test_not_discussed_question(db: Database, note: Path) -> None:
    service, _ = make(db, FakeLLMBackend())
    task = await done(service.start(MM3, note, "Zebras?"))
    assert task.result["answer"].text == "This was not discussed in the meeting."


async def test_model_is_new_meetings_default_not_the_notes_or_ask(db: Database, note: Path) -> None:
    service, settings = make(
        db, FakeLLMBackend(is_local=False), default="cloud", consent_remembered=True
    )
    choice = service.choose()
    assert (choice.name, choice.model) == ("cloud", "vendor/model")
    settings.llm.backends["cloud"].default_model = "vendor/other"  # changed in Settings
    assert service.choose().model == "vendor/other"
    assert service.describe()["model"] == "vendor/other"


async def test_no_default_model_is_a_clear_error(db: Database, note: Path) -> None:
    service, settings = make(db, FakeLLMBackend(kind="ollama"))
    settings.llm.backends["ollama"].default_model = None
    with pytest.raises(MM3Error) as exc:
        service.start(MM3, note, "Q?")
    assert exc.value.code == "E_CHAT_NO_MODEL" and "Settings → Language models" in exc.value.hint
    assert service.describe()["ok"] is False


@pytest.mark.parametrize(
    ("cfg", "tick", "tick_for", "allowed"),
    [
        ({}, False, None, False),
        ({"consent_remembered": True}, False, None, True),
        ({"ask_consent_remembered": True}, False, None, False),  # the Ask-AI switch is not enough
        ({}, True, "cloud", True),
        ({}, True, "other-backend", False),  # the tick belongs to the backend it was given for
    ],
)
async def test_cloud_consent_matrix(
    db: Database,
    note: Path,
    cfg: dict[str, bool],
    tick: bool,
    tick_for: str | None,
    allowed: bool,
) -> None:
    backend = FakeLLMBackend(is_local=False)
    service, _ = make(db, backend, default="cloud", **cfg)
    if not allowed:
        with pytest.raises(MM3Error) as exc:
            service.start(MM3, note, "Q?", cloud_consent=tick, consent_backend=tick_for)
        assert exc.value.code == "E_CONSENT_REQUIRED" and exc.value.status_code == 403
        await asyncio.sleep(0)
        assert backend.calls == []  # nothing was sent
        return
    task = await done(service.start(MM3, note, "Q?", cloud_consent=tick, consent_backend=tick_for))
    assert task.state is TaskState.DONE and len(backend.calls) == 1


async def test_one_question_at_a_time_and_cancel_stores_nothing(db: Database, note: Path) -> None:
    service, _ = make(db, FakeLLMBackend(delay=5))
    task = service.start(MM3, note, "First?")
    await asyncio.sleep(0.05)
    with pytest.raises(MM3Error) as exc:
        service.start(MM3, note, "Second?")
    assert exc.value.code == "E_CHAT_RUNNING" and exc.value.status_code == 409
    await service.cancel(task)
    assert task.state is TaskState.CANCELLED
    assert service.messages(MM3) == []


async def test_local_model_waits_for_the_gpu_gate(db: Database, note: Path) -> None:
    gate = Gate()
    gate.is_busy = True
    gate.release.clear()
    service, _ = make(db, FakeLLMBackend(), gate=gate)
    task = service.start(MM3, note, "Q?")
    for _ in range(50):
        await asyncio.sleep(0.01)
        if task.message == WAITING:
            break
    assert task.message == WAITING and task.info["waiting"] is True
    gate.release.set()
    await done(task)
    assert task.state is TaskState.DONE and gate.holds == 1


async def test_cloud_model_does_not_take_the_gate(db: Database, note: Path) -> None:
    gate = Gate()
    service, _ = make(
        db, FakeLLMBackend(is_local=False), default="cloud", gate=gate, consent_remembered=True
    )
    await done(service.start(MM3, note, "Q?"))
    assert gate.holds == 0


async def test_local_chat_keeps_one_num_ctx(db: Database, note: Path) -> None:
    backend = FakeLLMBackend(window=32_000)
    service, _ = make(db, backend)
    await done(service.start(MM3, note, "First question about the funnel?"))
    await done(service.start(MM3, note, "A follow-up " + "with more words " * 40))
    sizes = {r.num_ctx for r in backend.calls}
    assert len(sizes) == 1 and next(iter(sizes)) is not None
    assert next(iter(sizes)) % 2048 == 0
    second = backend.calls[1]
    assert [m.role for m in second.messages] == ["user", "assistant", "user"]


async def test_cloud_chat_sends_no_num_ctx(db: Database, note: Path) -> None:
    backend = FakeLLMBackend(is_local=False)
    service, _ = make(db, backend, default="cloud", consent_remembered=True)
    await done(service.start(MM3, note, "Q?"))
    assert backend.calls[0].num_ctx is None


async def test_too_long_meeting_says_so_in_the_answer(db: Database, note: Path) -> None:
    companion = note.with_name(COMPANION)
    text = companion.read_text()
    lines = [
        f'{{"id":{i},"start":{20 + i * 6}.0,"end":{25 + i * 6}.0,"label":"SPEAKER_01",'
        f'"text":" Routine status item {i} went fine and nothing else happened today.","words":[]}}'
        for i in range(4, 1600)
    ]
    companion.write_text(text.replace("\n-->", "\n" + "\n".join(lines) + "\n-->"))
    backend = FakeLLMBackend(window=8192)
    service, settings = make(db, backend)
    settings.generation.max_context = 8192
    task = await done(service.start(MM3, note, "Who will add the funnel events?"))
    assert task.state is TaskState.DONE, task.error
    answer = task.result["answer"]
    assert answer.coverage and answer.coverage.startswith(
        "This meeting is too long for qwen3:8b to read in full; it read the note and the "
    )
    assert "funnel events" in backend.calls[0].system_text()  # the matching part was sent
    assert service.messages(MM3)[-1].coverage == answer.coverage


async def test_missing_transcript_reads_the_note_alone(db: Database, note: Path) -> None:
    note.with_name(COMPANION).unlink()
    service, _ = make(db, FakeLLMBackend())
    task = await done(service.start(MM3, note, "What was decided?"))
    assert "read the note alone" in (task.result["answer"].coverage or "")


async def test_empty_answer_is_an_error_and_not_stored(db: Database, note: Path) -> None:
    service, _ = make(db, FakeLLMBackend(responder=lambda _r: "<think>hmm</think>"))
    task = await done(service.start(MM3, note, "Q?"))
    assert task.state is TaskState.FAILED and task.error and task.error.code == "E_CHAT_EMPTY"
    assert service.messages(MM3) == []


async def test_question_limits(db: Database, note: Path) -> None:
    service, _ = make(db, FakeLLMBackend())
    for bad, code in (("   ", "E_CHAT_EMPTY_QUESTION"), ("x" * 2001, "E_CHAT_QUESTION_TOO_LONG")):
        with pytest.raises(MM3Error) as exc:
            service.start(MM3, note, bad)
        assert exc.value.code == code


async def test_invented_times_are_dropped(db: Database, note: Path) -> None:
    def responder(_req: GenerateRequest) -> str:
        return "Bob offered [00:08]. It ships in week two [33:33]."

    service, _ = make(db, FakeLLMBackend(responder=responder))
    task = await done(service.start(MM3, note, "Q?"))
    assert task.result["answer"].text == "Bob offered [00:08]. It ships in week two."
    assert task.result["dropped_times"] == 1


# -- the store and migration 6 ---------------------------------------------------------------


def test_clear_and_clear_all(db: Database) -> None:
    store = ChatStore(db)
    store.add_exchange("a", "q1", "a1", backend="b", model="m", coverage=None)
    store.add_exchange("a", "q2", "a2", backend="b", model="m", coverage="cov")
    store.add_exchange("b", "q3", "a3", backend="b", model="m", coverage=None)
    assert [m.text for m in store.messages("a")] == ["q1", "a1", "q2", "a2"]
    assert [m.text for m in store.messages("b")] == ["q3", "a3"]  # never another meeting's
    assert store.messages("a")[3].coverage == "cov"
    assert (store.count(), store.meetings()) == (6, 2)
    assert store.clear("a") == 4
    assert store.messages("a") == [] and store.count() == 2
    assert store.clear_all() == 2 and store.count() == 0


def test_clearing_truncates_the_wal(db: Database, tmp_path: Path) -> None:
    store = ChatStore(db)
    store.add_exchange(
        "a", "secret question", "secret answer", backend="b", model="m", coverage=None
    )
    store.clear("a")
    wal = tmp_path / "mm3.db-wal"
    assert not wal.exists() or wal.stat().st_size == 0
    assert b"secret answer" not in (tmp_path / "mm3.db").read_bytes()


def test_migration_from_version_5(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path, isolation_level=None)
    assert migrate(conn, MIGRATIONS[:5]) == 5
    conn.execute(
        "INSERT INTO answers (id, question, asked_at) VALUES ('x', 'kept?', '2026-12-01T00:00:00')"
    )
    assert migrate(conn) == 6
    assert conn.execute("SELECT question FROM answers").fetchone()[0] == "kept?"
    cols = [r[1] for r in conn.execute("PRAGMA table_info(meeting_chats)")]
    assert cols == ["id", "mm3_id", "role", "text", "backend", "model", "created_at", "coverage"]
    indexes = [r[1] for r in conn.execute("PRAGMA index_list(meeting_chats)")]
    assert "meeting_chats_mm3_id" in indexes
    conn.close()
