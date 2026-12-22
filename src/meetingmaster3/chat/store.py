"""Meeting chat history in ``mm3.db`` (table ``meeting_chats``, migration 6; ADR-0057).

One row per message, indexed by meeting. A question and its answer are saved together, in one
transaction, when the answer is finished; a cancelled or failed question is never stored. The
history is never written to the vault. Deleting it really deletes it: the WAL is truncated
afterwards, as for voiceprints, so no copy stays in ``mm3.db-wal``.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from meetingmaster3.storage.db import Database

TABLE = "meeting_chats"


@dataclass(frozen=True)
class ChatMessage:
    id: int
    mm3_id: str
    role: str
    text: str
    backend: str
    model: str
    created_at: dt.datetime
    coverage: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role": self.role,
            "text": self.text,
            "backend": self.backend,
            "model": self.model,
            "created_at": self.created_at.isoformat(timespec="seconds"),
            "coverage": self.coverage,
        }


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


def _row(row: Any) -> ChatMessage:
    return ChatMessage(
        id=int(row["id"]),
        mm3_id=str(row["mm3_id"]),
        role=str(row["role"]),
        text=str(row["text"]),
        backend=str(row["backend"] or ""),
        model=str(row["model"] or ""),
        created_at=dt.datetime.fromisoformat(str(row["created_at"])),
        coverage=row["coverage"],
    )


class ChatStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def messages(self, mm3_id: str) -> list[ChatMessage]:
        rows = self.db.fetchall(
            f"SELECT * FROM {TABLE} WHERE mm3_id = ? ORDER BY id",  # noqa: S608 - constant
            (mm3_id,),
        )
        return [_row(r) for r in rows]

    def add_exchange(
        self,
        mm3_id: str,
        question: str,
        answer: str,
        *,
        backend: str,
        model: str,
        coverage: str | None,
        asked_at: dt.datetime | None = None,
    ) -> tuple[ChatMessage, ChatMessage]:
        """Save a question and its answer together."""
        asked = (asked_at or _now()).astimezone(dt.UTC).replace(microsecond=0)
        answered = max(_now(), asked)
        sql = (
            f"INSERT INTO {TABLE} (mm3_id, role, text, backend, model, created_at, coverage)"  # noqa: S608
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
        )
        with self.db.transaction() as conn:
            q = conn.execute(
                sql, (mm3_id, "user", question, backend, model, asked.isoformat(), None)
            )
            a = conn.execute(
                sql, (mm3_id, "assistant", answer, backend, model, answered.isoformat(), coverage)
            )
            q_id, a_id = int(q.lastrowid or 0), int(a.lastrowid or 0)
        return (
            ChatMessage(q_id, mm3_id, "user", question, backend, model, asked),
            ChatMessage(a_id, mm3_id, "assistant", answer, backend, model, answered, coverage),
        )

    def count(self, mm3_id: str | None = None) -> int:
        if mm3_id is None:
            row = self.db.fetchone(f"SELECT COUNT(*) FROM {TABLE}")  # noqa: S608
        else:
            row = self.db.fetchone(
                f"SELECT COUNT(*) FROM {TABLE} WHERE mm3_id = ?",  # noqa: S608
                (mm3_id,),
            )
        return int(row[0]) if row else 0

    def meetings(self) -> int:
        """How many meetings have a chat."""
        row = self.db.fetchone(f"SELECT COUNT(DISTINCT mm3_id) FROM {TABLE}")  # noqa: S608
        return int(row[0]) if row else 0

    def clear(self, mm3_id: str) -> int:
        """Delete one meeting's chat. Returns the number of messages deleted."""
        with self.db.transaction() as conn:
            cur = conn.execute(f"DELETE FROM {TABLE} WHERE mm3_id = ?", (mm3_id,))  # noqa: S608
            deleted = cur.rowcount
        self.db.checkpoint()
        return int(deleted)

    def clear_all(self) -> int:
        """Delete every meeting's chat. Returns the number of messages deleted."""
        with self.db.transaction() as conn:
            deleted = conn.execute(f"DELETE FROM {TABLE}").rowcount  # noqa: S608
        self.db.checkpoint()
        return int(deleted)
