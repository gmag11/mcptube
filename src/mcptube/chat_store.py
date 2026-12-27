"""SQLite persistence for Ask Wiki conversations."""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Owner of the conversations created while authentication is disabled.
LOCAL_OWNER = 0
_TITLE_LENGTH = 40


class ChatStore:
    """Stores conversations; every operation is restricted to one owner."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path).expanduser()
        self._ready = False

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        if not self._ready:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self._db_path.touch(mode=0o600)
                self._db_path.chmod(0o600)
            except OSError as exc:
                logger.warning("Could not restrict permissions of %s: %s", self._db_path, exc)
        conn = sqlite3.connect(self._db_path, timeout=30.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if not self._ready:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS chats (
                        id TEXT PRIMARY KEY,
                        owner_id INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_chats_owner ON chats(owner_id, updated_at);
                    CREATE TABLE IF NOT EXISTS chat_messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                        role TEXT NOT NULL,
                        text TEXT NOT NULL,
                        sources TEXT NOT NULL DEFAULT '[]',
                        stats TEXT,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_chat_messages_chat ON chat_messages(chat_id, id);
                    """
                )
                self._ready = True
            with conn:
                yield conn
        finally:
            conn.close()

    def list(self, owner_id: int) -> list[dict[str, Any]]:
        """Return the owner's conversations, most recently used first."""
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT id, title, created_at, updated_at FROM chats "
                "WHERE owner_id = ? ORDER BY updated_at DESC",
                (owner_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get(self, chat_id: str, owner_id: int) -> dict[str, Any] | None:
        """Return a conversation with its messages, or None if the owner has no such chat."""
        with self._connection() as conn:
            chat = conn.execute(
                "SELECT id, title, created_at, updated_at FROM chats WHERE id = ? AND owner_id = ?",
                (chat_id, owner_id),
            ).fetchone()
            if chat is None:
                return None
            rows = conn.execute(
                "SELECT role, text, sources, stats, created_at FROM chat_messages "
                "WHERE chat_id = ? ORDER BY id",
                (chat_id,),
            ).fetchall()
        messages = [
            {
                **dict(row),
                "sources": json.loads(row["sources"]),
                "stats": json.loads(row["stats"]) if row["stats"] else None,
            }
            for row in rows
        ]
        return {**dict(chat), "messages": messages}

    def add_exchange(
        self,
        owner_id: int,
        question: str,
        answer: str,
        *,
        chat_id: str | None = None,
        title: str | None = None,
        sources: list[dict[str, Any]] | None = None,
        stats: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Save a question and its answer, creating the conversation when no ID is given.

        New conversations are named with the title or, without one, with the question.

        Returns the conversation summary, or None if it was deleted in the meantime.
        """
        now = datetime.now(UTC).isoformat()
        with self._connection() as conn:
            if chat_id is None:
                chat_id = uuid.uuid4().hex
                title = " ".join((title or question).split())
                if len(title) > _TITLE_LENGTH:
                    title = title[:_TITLE_LENGTH].rsplit(" ", 1)[0].rstrip(",;:") + "…"
                conn.execute(
                    "INSERT INTO chats (id, owner_id, title, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (chat_id, owner_id, title, now, now),
                )
            elif not conn.execute(
                "UPDATE chats SET updated_at = ? WHERE id = ? AND owner_id = ?",
                (now, chat_id, owner_id),
            ).rowcount:
                return None
            conn.executemany(
                "INSERT INTO chat_messages (chat_id, role, text, sources, stats, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (chat_id, "user", question, "[]", None, now),
                    (
                        chat_id,
                        "assistant",
                        answer,
                        json.dumps(sources or [], ensure_ascii=False),
                        json.dumps(stats) if stats else None,
                        now,
                    ),
                ],
            )
            row = conn.execute(
                "SELECT id, title, created_at, updated_at FROM chats WHERE id = ?", (chat_id,)
            ).fetchone()
        return dict(row)

    def delete(self, chat_id: str, owner_id: int) -> bool:
        """Delete a conversation. Returns whether the owner had it."""
        with self._connection() as conn:
            return bool(
                conn.execute(
                    "DELETE FROM chats WHERE id = ? AND owner_id = ?", (chat_id, owner_id)
                ).rowcount
            )
