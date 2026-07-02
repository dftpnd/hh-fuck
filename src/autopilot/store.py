"""SQLite-хранилище: история откликов и дедупликация.

Задачи:
- не откликаться дважды на одну вакансию (дедуп по vacancy_id);
- вести историю: на что откликнулись, каким письмом, когда, с каким исходом;
- знать, сколько откликов уже сделано за сутки (дневной лимит).
- (чат сейчас не используется, но методы дедупа сообщений сохранены).
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS handled_messages (
    message_id TEXT PRIMARY KEY,
    replied_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS applications (
    vacancy_id TEXT PRIMARY KEY,
    title      TEXT,
    url        TEXT,
    status     TEXT NOT NULL,        -- applied | failed
    letter     TEXT,
    created_at TEXT DEFAULT (datetime('now','localtime'))
);
-- Наш статус по каждому чату + «отпечаток» состояния ячейки списка на момент
-- обработки. Если отпечаток не изменился — чат можно пропустить НЕ открывая
-- (без read_chat и LLM). state: answered|form_done|form_manual|left|interview|
-- human|final|idle (наше последнее сообщение/нечего делать).
CREATE TABLE IF NOT EXISTS chats (
    chat_id     TEXT PRIMARY KEY,
    state       TEXT,
    fingerprint TEXT,
    employer    TEXT,
    title       TEXT,
    updated_at  TEXT DEFAULT (datetime('now','localtime'))
);
"""


class Store:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    # --- чат (не используется в hh v1) ---
    def message_seen(self, message_id: str) -> bool:
        cur = self._conn.execute(
            "SELECT 1 FROM handled_messages WHERE message_id = ?", (message_id,)
        )
        return cur.fetchone() is not None

    def mark_message(self, message_id: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO handled_messages(message_id) VALUES (?)", (message_id,)
        )
        self._conn.commit()

    # --- статусы чатов ---
    def chat_fingerprint(self, chat_id: str) -> str | None:
        """Сохранённый «отпечаток» состояния чата (None, если чат ещё не обрабатывали)."""
        cur = self._conn.execute(
            "SELECT fingerprint FROM chats WHERE chat_id = ?", (chat_id,)
        )
        row = cur.fetchone()
        return row[0] if row else None

    def set_chat_state(
        self, chat_id: str, state: str, fingerprint: str,
        employer: str = "", title: str = "",
    ) -> None:
        """Запомнить наш статус чата и отпечаток состояния ячейки на этот момент."""
        self._conn.execute(
            "INSERT INTO chats(chat_id, state, fingerprint, employer, title, updated_at) "
            "VALUES (?, ?, ?, ?, ?, datetime('now','localtime')) "
            "ON CONFLICT(chat_id) DO UPDATE SET "
            "state=excluded.state, fingerprint=excluded.fingerprint, "
            "employer=excluded.employer, title=excluded.title, updated_at=excluded.updated_at",
            (chat_id, state, fingerprint, employer, title),
        )
        self._conn.commit()

    def chat_states(self) -> dict[str, int]:
        """Сводка по нашим статусам чатов, напр. {'answered': 5, 'left': 12}."""
        cur = self._conn.execute("SELECT state, COUNT(*) FROM chats GROUP BY state")
        return {row[0]: int(row[1]) for row in cur.fetchall()}

    # --- отклики на вакансии ---
    def has_application(self, vacancy_id: str) -> bool:
        """Уже обрабатывали эту вакансию (успешно или с ошибкой)?"""
        cur = self._conn.execute(
            "SELECT 1 FROM applications WHERE vacancy_id = ?", (vacancy_id,)
        )
        return cur.fetchone() is not None

    def record_application(
        self, vacancy_id: str, title: str, url: str, status: str, letter: str | None
    ) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO applications(vacancy_id, title, url, status, letter) "
            "VALUES (?, ?, ?, ?, ?)",
            (vacancy_id, title, url, status, letter),
        )
        self._conn.commit()

    def applied_today(self) -> int:
        """Сколько успешных откликов сделано сегодня (для дневного лимита)."""
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM applications "
            "WHERE status = 'applied' AND date(created_at) = date('now','localtime')"
        )
        return int(cur.fetchone()[0])

    def stats(self) -> dict[str, int]:
        """Сводка истории по статусам, напр. {'applied': 12, 'failed': 3}."""
        cur = self._conn.execute(
            "SELECT status, COUNT(*) FROM applications GROUP BY status"
        )
        return {row[0]: int(row[1]) for row in cur.fetchall()}

    def close(self) -> None:
        self._conn.close()
