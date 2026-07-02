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
