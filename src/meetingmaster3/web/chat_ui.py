"""Ask AI about this meeting: the review page's chat panel routes (Phase 16b, ADR-0057, R34).

Every request names the note by its vault-relative ``path`` where it reads the meeting, and goes
through the review workspace's ``_locate`` (confined to the vault, same ``mm3-id``). State
changes are POST/DELETE and pass the CSRF middleware (S2). Answers are rendered by
``web.render`` (S3): raw HTML is escaped, images are not rendered and only safe links pass;
``[mm:ss]`` becomes a button that seeks the player. Opening the panel (``GET .../chat``) makes
no request to any model provider.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from pydantic import ConfigDict, Field

from meetingmaster3.chat.service import MAX_QUESTION_CHARS, ChatService
from meetingmaster3.chat.store import ChatMessage
from meetingmaster3.errors import MM3Error
from meetingmaster3.review.progress import LongTask, TaskState
from meetingmaster3.review.workspace import check_mm3_id
from meetingmaster3.web.render import render_markdown
from meetingmaster3.web.review import NoteRef, _body, _locate

router = APIRouter()


def chat_service(request: Request) -> ChatService:
    service: ChatService | None = getattr(request.app.state, "chat", None)
    if service is None:
        raise MM3Error(
            "E_CHAT_UNAVAILABLE",
            "Ask AI is not available right now.",
            "Restart MeetingMaster3.",
            status_code=503,
        )
    return service


def message_dict(message: ChatMessage) -> dict[str, Any]:
    out = message.to_dict()
    if message.role == "assistant":
        out["html"] = str(render_markdown(message.text, timestamps=True))
    return out


def _task_dict(task: LongTask) -> dict[str, Any]:
    snap = task.snapshot()
    if task.state is TaskState.DONE and isinstance(task.result, dict):
        snap["messages"] = [
            message_dict(task.result["question"]),
            message_dict(task.result["answer"]),
        ]
    return snap


class AskBody(NoteRef):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS * 4)
    cloud_consent: bool = False
    consent_backend: str | None = Field(default=None, max_length=200)


@router.get("/ui/review/{mm3_id}/chat")
async def chat_state(request: Request, mm3_id: str, path: str) -> dict[str, Any]:
    """The panel's model line, the saved conversation and a question still running (after a
    reload). No provider request."""
    _locate(request, mm3_id, path)
    mm3_id = check_mm3_id(mm3_id)
    service = chat_service(request)
    messages = await asyncio.to_thread(service.messages, mm3_id)
    running = service.running(mm3_id)
    return {
        "model": service.describe(),
        "messages": [message_dict(m) for m in messages],
        "task": running.snapshot() if running else None,
        "max_question": MAX_QUESTION_CHARS,
    }


@router.post("/ui/review/{mm3_id}/chat")
async def chat_ask(request: Request, mm3_id: str) -> dict[str, Any]:
    body = await _body(request, AskBody)
    _, path = _locate(request, mm3_id, body.path)
    task = chat_service(request).start(
        check_mm3_id(mm3_id),
        path,
        body.question,
        cloud_consent=body.cloud_consent,
        consent_backend=body.consent_backend,
    )
    return {"task": task.snapshot()}


@router.get("/ui/review/{mm3_id}/chat/task/{task_id}")
async def chat_task(request: Request, mm3_id: str, task_id: str) -> dict[str, Any]:
    """The question's progress with the text written so far (``info.partial``, shown as plain
    text), and when it is done the saved question and answer (rendered)."""
    task = chat_service(request).task(check_mm3_id(mm3_id), task_id)
    return {"task": _task_dict(task)}


@router.post("/ui/review/{mm3_id}/chat/task/{task_id}/cancel")
async def chat_cancel(request: Request, mm3_id: str, task_id: str) -> dict[str, Any]:
    service = chat_service(request)
    task = service.task(check_mm3_id(mm3_id), task_id)
    await service.cancel(task)
    return {"task": task.snapshot()}


@router.delete("/ui/review/{mm3_id}/chat")
async def chat_clear(request: Request, mm3_id: str) -> dict[str, Any]:
    """Clear chat: stop a running question and delete this meeting's messages for real."""
    body = await _body(request, NoteRef)
    _locate(request, mm3_id, body.path)
    mm3_id = check_mm3_id(mm3_id)
    service = chat_service(request)
    running = service.running(mm3_id)
    if running is not None:
        await service.cancel(running)
    deleted = await asyncio.to_thread(service.clear, mm3_id)
    return {"deleted": deleted}
