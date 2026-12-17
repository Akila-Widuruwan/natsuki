"""
SQLite conversation memory.

Keeps a short rolling window of messages per chat so Natsuki remembers what
was just being talked about. Deliberately small: every message we replay costs
input tokens, and free-tier keys have a 250K tokens-per-minute budget.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL,
    role    TEXT    NOT NULL,
    content TEXT    NOT NULL,
    ts      INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, id);

CREATE TABLE IF NOT EXISTS counters (
    name  TEXT PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Memory:
    def __init__(self, path: Path | str = config.DB_PATH) -> None:
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.executescript(SCHEMA)
        self._db.commit()

    # -- conversation -------------------------------------------------------
    def add(self, chat_id: int, role: str, content: str) -> None:
        content = (content or "").strip()
        if not content:
            return
        with self._lock:
            self._db.execute(
                "INSERT INTO messages (chat_id, role, content) VALUES (?, ?, ?)",
                (chat_id, role, content[:4000]),
            )
            self._db.commit()

    def history(self, chat_id: int, limit: int = config.MAX_HISTORY_MESSAGES) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT role, content FROM messages WHERE chat_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (chat_id, limit),
            ).fetchall()
        rows.reverse()
        return [{"role": r, "content": c} for r, c in rows]

    def clear(self, chat_id: int) -> int:
        with self._lock:
            cur = self._db.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
            self._db.commit()
        return cur.rowcount

    # -- counters -----------------------------------------------------------
    def bump(self, name: str, amount: int = 1) -> int:
        with self._lock:
            self._db.execute(
                "INSERT INTO counters (name, value) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET value = value + ?",
                (name, amount, amount),
            )
            self._db.commit()
            row = self._db.execute(
                "SELECT value FROM counters WHERE name = ?", (name,)
            ).fetchone()
        return row[0] if row else 0

    def total_messages(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) FROM messages").fetchone()
        return row[0] if row else 0

    # -- settings (survive /reset, which only clears messages) --------------
    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            self._db.commit()

    def delete_setting(self, key: str) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM settings WHERE key = ?", (key,))
            self._db.commit()
        return cur.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._db.close()
