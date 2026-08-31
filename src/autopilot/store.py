"""SQLite-хранилище: история откликов и дедупликация.

Задачи:
- не откликаться дважды на одну вакансию (дедуп по vacancy_id);
- вести историю: на что откликнулись, каким письмом, когда, с каким исходом;
- знать, сколько откликов уже сделано за сутки (дневной лимит).
- (чат сейчас не используется, но методы дедупа сообщений сохранены).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class PendingChat:
    profile: str
    chat_id: str
    employer: str
    title: str


@dataclass(slots=True)
class PendingReply:
    update_id: int
    profile: str
    chat_id: str
    text: str
    attempts: int


# Состояния чата, при которых ход за человеком (значения tasks.chat_state.ChatState;
# импортировать оттуда нельзя — пакет tasks сам тянет store).
_NEEDS_USER_STATES = ("human", "form_manual")


def _norm(text: str | None) -> str:
    return " ".join((text or "").split()).lower()


def _clone_key(employer: str | None, title: str | None) -> tuple[str, str] | None:
    emp = _norm(employer)
    if not emp:
        return None
    return (emp, _norm(title))


def _rank_clones(clones: list[tuple], applied: set[str]) -> list[tuple]:
    return sorted(
        clones, key=lambda c: (c[0] in applied, c[1] or 0, c[2] or ""), reverse=True
    )


_SCHEMA = """
CREATE TABLE IF NOT EXISTS handled_messages (
    message_id TEXT PRIMARY KEY,
    replied_at TEXT DEFAULT (datetime('now','localtime'))
);
-- Отклики ПО ПРОФИЛЮ (каждый аккаунт — свой человек/резюме): один и тот же
-- vacancy_id может быть у нескольких профилей, поэтому ключ составной. Дедуп и
-- суточный лимит считаются в пределах профиля.
CREATE TABLE IF NOT EXISTS applications (
    profile    TEXT NOT NULL DEFAULT 'fullstack',
    vacancy_id TEXT NOT NULL,
    title      TEXT,
    url        TEXT,
    status     TEXT NOT NULL,        -- applied | failed | already | questions
    letter     TEXT,
    created_at TEXT DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (profile, vacancy_id)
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
-- Общий ПУЛ вакансий: скан складывает сюда всю найденную выдачу (union поисков),
-- один раз на все профили. embedding — вектор описания (для подбора под резюме).
-- «Отработанность» теперь ПО ПРОФИЛЮ (см. applications), поэтому глобального
-- status здесь нет — пул общий, каждый профиль берёт из него релевантное.
-- Скан кладёт лёгкую строку (body = текст карточки выдачи, вектор от неё). Отдельный
-- проход enrich открывает вакансию, дописывает ПОЛНОЕ описание (body), дату публикации
-- (published_at, ISO YYYY-MM-DD) и пересчитывает embedding от полного текста; enriched=1.
CREATE TABLE IF NOT EXISTS queue (
    profile      TEXT NOT NULL DEFAULT 'fullstack',
    vacancy_id   TEXT NOT NULL,
    group_name   TEXT NOT NULL,
    title        TEXT,
    url          TEXT,
    body         TEXT,
    embedding    BLOB,
    published_at TEXT,
    employer     TEXT,
    enriched     INTEGER NOT NULL DEFAULT 0,
    unavailable  INTEGER NOT NULL DEFAULT 0,
    title_fit    INTEGER,
    title_why    TEXT,
    attempts     INTEGER NOT NULL DEFAULT 0,
    found_at     TEXT DEFAULT (datetime('now','localtime')),
    PRIMARY KEY (profile, vacancy_id)
);
-- Пинги «нужен сам пользователь», отправленные в TG. answered_at — момент, когда
-- вопрос закрыт: мой ответ ушёл из TG в чат или чат-проход увидел, что человек
-- больше не нужен. Непогашенные строки — это список чатов, которые ждут меня
-- (кнопка «Ответить» в виджете здоровья).
CREATE TABLE IF NOT EXISTS notify_targets (
    tg_message_id INTEGER PRIMARY KEY,
    profile       TEXT NOT NULL,
    chat_id       TEXT NOT NULL,
    created_at    TEXT DEFAULT (datetime('now','localtime')),
    answered_at   TEXT
);
CREATE TABLE IF NOT EXISTS pending_replies (
    update_id  INTEGER PRIMARY KEY,
    profile    TEXT NOT NULL,
    chat_id    TEXT NOT NULL,
    text       TEXT NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS tg_state (
    id     INTEGER PRIMARY KEY CHECK (id = 0),
    offset INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    profile TEXT NOT NULL,
    kind    TEXT NOT NULL,
    ts      TEXT DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS events_profile_ts ON events(profile, ts);
CREATE TABLE IF NOT EXISTS profile_meta (
    profile      TEXT PRIMARY KEY,
    top_json     TEXT,
    ranked_count INTEGER NOT NULL DEFAULT 0,
    unjudged_shortlist INTEGER NOT NULL DEFAULT 0,
    updated_at   TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS scan_runs (
    profile TEXT NOT NULL,
    ran_on  TEXT NOT NULL,
    ran_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_scan_runs_day ON scan_runs(profile, ran_on);
"""


class Store:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()
        self._collapse_clones()

    def _migrate(self) -> None:
        """Дотянуть старую БД до текущей схемы (общий пул + отклики по профилю)."""
        app_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(applications)")}
        if "profile" not in app_cols:
            # Старая схема: PK по vacancy_id, без профиля. Пересоздаём с составным
            # ключом; существующие отклики считаем профилем 'fullstack' (это была
            # единственная учётка до профилей).
            self._conn.executescript(
                """
                CREATE TABLE applications_new (
                    profile    TEXT NOT NULL DEFAULT 'fullstack',
                    vacancy_id TEXT NOT NULL,
                    title      TEXT,
                    url        TEXT,
                    status     TEXT NOT NULL,
                    letter     TEXT,
                    created_at TEXT DEFAULT (datetime('now','localtime')),
                    PRIMARY KEY (profile, vacancy_id)
                );
                INSERT INTO applications_new
                    (profile, vacancy_id, title, url, status, letter, created_at)
                    SELECT 'fullstack', vacancy_id, title, url, status, letter, created_at
                    FROM applications;
                DROP TABLE applications;
                ALTER TABLE applications_new RENAME TO applications;
                """
            )
        q_pk = self._conn.execute("PRAGMA table_info(queue)").fetchall()
        old_queue_cols = {r[1] for r in q_pk}
        q_has_profile = "profile" in old_queue_cols
        if q_pk and not q_has_profile:
            def src(col: str, default: str) -> str:
                return col if col in old_queue_cols else default

            select_list = ", ".join([
                "'fullstack'",
                "vacancy_id",
                "group_name",
                "title",
                "url",
                "body",
                src("embedding", "NULL"),
                src("published_at", "NULL"),
                src("employer", "NULL"),
                src("enriched", "0"),
                src("unavailable", "0"),
                src("found_at", "datetime('now','localtime')"),
            ])
            self._conn.executescript(
                """
                CREATE TABLE queue_new (
                    profile      TEXT NOT NULL DEFAULT 'fullstack',
                    vacancy_id   TEXT NOT NULL,
                    group_name   TEXT NOT NULL,
                    title        TEXT, url TEXT, body TEXT, embedding BLOB,
                    published_at TEXT, employer TEXT,
                    enriched     INTEGER NOT NULL DEFAULT 0,
                    unavailable  INTEGER NOT NULL DEFAULT 0,
                    found_at     TEXT DEFAULT (datetime('now','localtime')),
                    PRIMARY KEY (profile, vacancy_id)
                );
                """
            )
            self._conn.execute(
                "INSERT INTO queue_new "
                "(profile, vacancy_id, group_name, title, url, body, embedding, "
                "published_at, employer, enriched, unavailable, found_at) "
                f"SELECT {select_list} FROM queue"
            )
            self._conn.executescript(
                "DROP TABLE queue; ALTER TABLE queue_new RENAME TO queue;"
            )
        q_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(queue)")}
        if "embedding" not in q_cols:
            self._conn.execute("ALTER TABLE queue ADD COLUMN embedding BLOB")
        # Дата публикации и флаг «обогащена» (открыли вакансию, взяли полное описание
        # + дату, пересчитали вектор). Старые строки — enriched=0, доберёт проход enrich.
        if "published_at" not in q_cols:
            self._conn.execute("ALTER TABLE queue ADD COLUMN published_at TEXT")
        if "enriched" not in q_cols:
            self._conn.execute(
                "ALTER TABLE queue ADD COLUMN enriched INTEGER NOT NULL DEFAULT 0"
            )
        # Имя компании (работодателя): скан берёт с карточки выдачи, enrich — со
        # страницы вакансии. Нужен для правила «одной компании — один отклик в день»
        # (одну и ту же вакансию выкладывают в разных городах). Старые строки — NULL.
        if "employer" not in q_cols:
            self._conn.execute("ALTER TABLE queue ADD COLUMN employer TEXT")
        # Вакансия недоступна всем (hh отдал 403: снята/в архиве/ограничена). Такую
        # не обогащаем и не откликаемся — убираем из очереди enrich, но строку
        # держим, чтобы скан не заводил её заново. Старые строки — 0.
        if "unavailable" not in q_cols:
            self._conn.execute(
                "ALTER TABLE queue ADD COLUMN unavailable INTEGER NOT NULL DEFAULT 0"
            )
        # Балл заголовка от LLM-судьи (0-10) и его причина: эмбеддинг заголовок почти
        # не видит, и чужие роли проходили по телу описания (см. tasks/title_fit).
        # NULL — «не судили»: такая строка в отклик не идёт, её доберёт бэкфилл.
        if "title_fit" not in q_cols:
            self._conn.execute("ALTER TABLE queue ADD COLUMN title_fit INTEGER")
        if "title_why" not in q_cols:
            self._conn.execute("ALTER TABLE queue ADD COLUMN title_why TEXT")
        # Счётчик безрезультатных заходов на вакансию: исходы вроде «полей на форме
        # нет» терминальной записи не оставляют (это не вина вакансии), и без счётчика
        # такая строка возвращалась в КАЖДЫЙ проход — живой случай: 25 заходов за сутки
        # на одну и ту же. Успешный/терминальный исход пишет applications и снимает
        # вопрос сам, а серия пустых заходов снимает вакансию из пула.
        if "attempts" not in q_cols:
            self._conn.execute(
                "ALTER TABLE queue ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0"
            )
        # scan_runs: раньше был PK (profile, ran_on) — «один скан в сутки» на уровне
        # схемы. Теперь сканов несколько за день, поэтому строка на КАЖДЫЙ запуск
        # со временем (ran_at); старые дни переносим как полночь.
        sr_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(scan_runs)")}
        if sr_cols and "ran_at" not in sr_cols:
            self._conn.executescript(
                """
                CREATE TABLE scan_runs_new (
                    profile TEXT NOT NULL,
                    ran_on  TEXT NOT NULL,
                    ran_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
                );
                INSERT INTO scan_runs_new(profile, ran_on, ran_at)
                    SELECT profile, ran_on, ran_on || ' 00:00:00' FROM scan_runs;
                DROP TABLE scan_runs;
                ALTER TABLE scan_runs_new RENAME TO scan_runs;
                CREATE INDEX IF NOT EXISTS idx_scan_runs_day ON scan_runs(profile, ran_on);
                """
            )
        nt_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(notify_targets)")}
        if nt_cols and "answered_at" not in nt_cols:
            self._conn.execute("ALTER TABLE notify_targets ADD COLUMN answered_at TEXT")
        pm_cols = {r[1] for r in self._conn.execute("PRAGMA table_info(profile_meta)")}
        if pm_cols and "ranked_count" not in pm_cols:
            self._conn.execute(
                "ALTER TABLE profile_meta ADD COLUMN ranked_count INTEGER NOT NULL DEFAULT 0"
            )
        if pm_cols and "unjudged_shortlist" not in pm_cols:
            self._conn.execute(
                "ALTER TABLE profile_meta "
                "ADD COLUMN unjudged_shortlist INTEGER NOT NULL DEFAULT 0"
            )

    def _applied_ids(self, profile: str) -> set[str]:
        return {
            r[0] for r in self._conn.execute(
                "SELECT DISTINCT vacancy_id FROM applications WHERE profile = ?", (profile,)
            )
        }

    def _clone_group(self, profile: str, key: tuple[str, str]) -> list[tuple]:
        return [
            (vid, enriched, found_at)
            for vid, employer, title, enriched, found_at in self._conn.execute(
                "SELECT vacancy_id, employer, title, enriched, found_at FROM queue "
                "WHERE profile = ? AND lower(trim(employer)) = ?",
                (profile, key[0]),
            )
            if _clone_key(employer, title) == key
        ]

    def _collapse_clones(self) -> None:
        groups: dict[tuple[str, str, str], list[tuple]] = {}
        rows = self._conn.execute(
            "SELECT profile, vacancy_id, employer, title, enriched, found_at FROM queue "
            "WHERE employer IS NOT NULL AND employer <> ''"
        )
        for profile, vid, employer, title, enriched, found_at in rows:
            key = _clone_key(employer, title)
            if key is None:
                continue
            groups.setdefault((profile, key[0], key[1]), []).append((vid, enriched, found_at))
        drop: list[tuple[str, str]] = []
        applied_cache: dict[str, set[str]] = {}
        for (profile, *_), clones in groups.items():
            if len(clones) < 2:
                continue
            applied = applied_cache.setdefault(profile, self._applied_ids(profile))
            drop.extend((profile, c[0]) for c in _rank_clones(clones, applied)[1:])
        if drop:
            self._conn.executemany(
                "DELETE FROM queue WHERE profile = ? AND vacancy_id = ?", drop
            )
            self._conn.commit()

    def _collapse_group(self, profile: str, employer: str, title: str) -> None:
        key = _clone_key(employer, title)
        if key is None:
            return
        clones = self._clone_group(profile, key)
        if len(clones) < 2:
            return
        drop = [(profile, c[0]) for c in _rank_clones(clones, self._applied_ids(profile))[1:]]
        self._conn.executemany(
            "DELETE FROM queue WHERE profile = ? AND vacancy_id = ?", drop
        )
        self._conn.commit()

    def _clone_exists(self, profile: str, employer: str, title: str) -> bool:
        key = _clone_key(employer, title)
        if key is None:
            return False
        cur = self._conn.execute(
            "SELECT title FROM queue WHERE profile = ? AND lower(trim(employer)) = ?",
            (profile, key[0]),
        )
        return any(_norm(row[0]) == key[1] for row in cur)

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

    # Дедуп по СОДЕРЖИМОМУ вопроса в пределах чата: hh-«ИИ-помощник» иногда переспрашивает
    # тот же вопрос НОВЫМ сообщением (новый id) — дедуп по id это пропускает, и бот отвечает
    # по кругу. Ключ = нормализованный текст вопроса, чтобы «уже отвечали» ловилось по смыслу.
    @staticmethod
    def _question_key(chat_id: str, text: str) -> str:
        norm = " ".join((text or "").lower().split())
        digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]
        return f"q:{chat_id}:{digest}"

    def question_answered(self, chat_id: str, text: str) -> bool:
        """Мы уже отвечали в этом чате на вопрос с таким (нормализованным) текстом?"""
        return self.message_seen(self._question_key(chat_id, text))

    def mark_question(self, chat_id: str, text: str) -> None:
        """Запомнить, что на этот вопрос в этом чате уже ответили (защита от цикла переспросов)."""
        self.mark_message(self._question_key(chat_id, text))

    # --- статусы чатов ---
    def chat_fingerprint(self, chat_id: str) -> str | None:
        """Сохранённый «отпечаток» состояния чата (None, если чат ещё не обрабатывали)."""
        cur = self._conn.execute(
            "SELECT fingerprint FROM chats WHERE chat_id = ?", (chat_id,)
        )
        row = cur.fetchone()
        return row[0] if row else None

    def chat_state(self, chat_id: str) -> str | None:
        """Наш последний статус чата (None, если чат ещё не обрабатывали)."""
        cur = self._conn.execute("SELECT state FROM chats WHERE chat_id = ?", (chat_id,))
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
        stamp = (
            "NULL" if state in _NEEDS_USER_STATES else "datetime('now','localtime')"
        )
        self._conn.execute(
            f"UPDATE notify_targets SET answered_at = {stamp} WHERE chat_id = ?",
            (chat_id,),
        )
        self._conn.commit()

    def chat_states(self) -> dict[str, int]:
        """Сводка по нашим статусам чатов, напр. {'answered': 5, 'left': 12}."""
        cur = self._conn.execute("SELECT state, COUNT(*) FROM chats GROUP BY state")
        return {row[0]: int(row[1]) for row in cur.fetchall()}

    # --- отклики на вакансии (в пределах профиля) ---
    def has_application(self, profile: str, vacancy_id: str) -> bool:
        """Этот профиль уже обрабатывал эту вакансию (успешно или с ошибкой)?"""
        cur = self._conn.execute(
            "SELECT 1 FROM applications WHERE profile = ? AND vacancy_id = ?",
            (profile, vacancy_id),
        )
        return cur.fetchone() is not None

    def record_application(
        self, profile: str, vacancy_id: str, title: str, url: str,
        status: str, letter: str | None,
    ) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO "
            "applications(profile, vacancy_id, title, url, status, letter) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (profile, vacancy_id, title, url, status, letter),
        )
        self._conn.commit()

    def application_url(self, profile: str, title: str) -> str | None:
        cur = self._conn.execute(
            "SELECT url FROM applications "
            "WHERE profile = ? AND title = ? AND url IS NOT NULL AND url != '' "
            "ORDER BY created_at DESC LIMIT 1",
            (profile, title),
        )
        row = cur.fetchone()
        return row[0] if row else None

    def applied_today(self, profile: str) -> int:
        """Сколько успешных откликов сделано профилем сегодня (для дневного лимита)."""
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM applications "
            "WHERE profile = ? AND status = 'applied' "
            "AND date(created_at) = date('now','localtime')",
            (profile,),
        )
        return int(cur.fetchone()[0])

    def employers_applied_today(self, profile: str) -> set[str]:
        """Компании, получившие от профиля успешный отклик сегодня.

        Работодателя берём из пула (join по vacancy_id): в applications его нет.
        Основа правила «одной компании — один отклик в день» — одну вакансию часто
        выкладывают в нескольких городах, и в порядке «по свежести» бот без этого
        откликался на все копии подряд."""
        cur = self._conn.execute(
            "SELECT DISTINCT q.employer FROM applications a "
            "JOIN queue q ON q.vacancy_id = a.vacancy_id "
            "WHERE a.profile = ? AND a.status = 'applied' "
            "AND date(a.created_at) = date('now','localtime') "
            "AND q.employer IS NOT NULL AND q.employer != ''",
            (profile,),
        )
        return {row[0] for row in cur.fetchall()}

    def stats(self, profile: str) -> dict[str, int]:
        """Сводка истории профиля по статусам, напр. {'applied': 12, 'failed': 3}."""
        cur = self._conn.execute(
            "SELECT status, COUNT(*) FROM applications WHERE profile = ? GROUP BY status",
            (profile,),
        )
        return {row[0]: int(row[1]) for row in cur.fetchall()}

    # --- общий пул вакансий (скан наполняет, отклики каждого профиля берут релевантное) ---
    def enqueue(
        self, profile: str, group_name: str, vacancy_id: str, title: str, url: str,
        body: str, embedding: bytes | None = None, employer: str = "",
    ) -> bool:
        known = self._conn.execute(
            "SELECT 1 FROM queue WHERE profile = ? AND vacancy_id = ?",
            (profile, vacancy_id),
        ).fetchone()
        if known is not None:
            if embedding is not None:
                self._conn.execute(
                    "UPDATE queue SET embedding = ? "
                    "WHERE profile = ? AND vacancy_id = ? AND embedding IS NULL",
                    (embedding, profile, vacancy_id),
                )
            if employer:
                self._conn.execute(
                    "UPDATE queue SET employer = ? "
                    "WHERE profile = ? AND vacancy_id = ? AND (employer IS NULL OR employer = '')",
                    (employer, profile, vacancy_id),
                )
            self._conn.commit()
            return False
        if self._clone_exists(profile, employer, title):
            return False
        self._conn.execute(
            "INSERT INTO queue(profile, vacancy_id, group_name, title, url, body, embedding, employer) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (profile, vacancy_id, group_name, title, url, body, embedding, employer or None),
        )
        self._conn.commit()
        return True

    def candidates_for(self, profile: str) -> list[tuple]:
        cur = self._conn.execute(
            "SELECT q.vacancy_id, q.group_name, q.title, q.url, q.body, q.embedding, "
            "       q.published_at, q.employer, q.enriched, q.title_fit "
            "FROM queue q WHERE q.profile = ? AND q.unavailable = 0 AND NOT EXISTS ("
            "  SELECT 1 FROM applications a "
            "  WHERE a.vacancy_id = q.vacancy_id AND a.profile = ?"
            ")",
            (profile, profile),
        )
        return cur.fetchall()

    def candidates_to_enrich(self, profile: str, limit: int) -> list[tuple]:
        cur = self._conn.execute(
            f"SELECT q.vacancy_id, q.title, q.url FROM queue q "
            f"WHERE {self._UNENRICHED_WHERE} "
            "ORDER BY q.found_at DESC LIMIT ?",
            (profile, max(0, limit)),
        )
        return cur.fetchall()

    _UNJUDGED_WHERE = (
        "q.profile = ? AND q.enriched = 1 AND q.unavailable = 0 AND q.title_fit IS NULL "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM applications a "
        "  WHERE a.vacancy_id = q.vacancy_id AND a.profile = q.profile"
        ")"
    )

    def unjudged_count(self, profile: str) -> int:
        cur = self._conn.execute(
            f"SELECT COUNT(*) FROM queue q WHERE {self._UNJUDGED_WHERE}", (profile,)
        )
        return int(cur.fetchone()[0])

    def set_title_fit(self, profile: str, vacancy_id: str, fit: int, why: str = "") -> None:
        """Вердикт судьи заголовка (0-10) и его причина."""
        self._conn.execute(
            "UPDATE queue SET title_fit = ?, title_why = ? WHERE profile = ? AND vacancy_id = ?",
            (int(fit), (why or "").strip() or None, profile, vacancy_id),
        )
        self._conn.commit()

    def title_fits(self, profile: str) -> list[tuple]:
        """(vacancy_id, title_fit, title_why) по осуждённым вакансиям профиля."""
        cur = self._conn.execute(
            "SELECT vacancy_id, title_fit, title_why FROM queue "
            "WHERE profile = ? AND title_fit IS NOT NULL",
            (profile,),
        )
        return cur.fetchall()

    # Таблицы, где профиль оставляет след. Ключ дедупа/лимитов/счётчиков — колонка
    # profile, поэтому «забыть профиль» = вычистить его из каждой.
    _PROFILE_TABLES = (
        "queue", "applications", "events", "profile_meta", "scan_runs",
        "notify_targets", "pending_replies",
    )

    def forget_profile(self, profile: str) -> dict[str, int]:
        """Удалить профиль из БД целиком. Возвращает {таблица: сколько строк снято}.

        Нужно, когда направление закрыто: пул чужих вакансий иначе продолжает
        занимать место и попадать в счётчики, а история откликов воскресит дедуп,
        если профиль когда-нибудь заведут заново под тем же именем.
        """
        removed: dict[str, int] = {}
        for table in self._PROFILE_TABLES:
            cur = self._conn.execute(
                f"DELETE FROM {table} WHERE profile = ?", (profile,)
            )
            removed[table] = int(cur.rowcount)
        self._conn.commit()
        return removed

    def clear_title_fits(self, profile: str) -> int:
        """Сбросить вердикты профиля (правка target_role обесценивает старые баллы)."""
        cur = self._conn.execute(
            "UPDATE queue SET title_fit = NULL, title_why = NULL "
            "WHERE profile = ? AND title_fit IS NOT NULL",
            (profile,),
        )
        self._conn.commit()
        return int(cur.rowcount)

    def bump_attempt(self, profile: str, vacancy_id: str) -> int:
        """+1 к счётчику безрезультатных заходов, возвращает новое значение."""
        self._conn.execute(
            "UPDATE queue SET attempts = attempts + 1 "
            "WHERE profile = ? AND vacancy_id = ?",
            (profile, vacancy_id),
        )
        self._conn.commit()
        cur = self._conn.execute(
            "SELECT attempts FROM queue WHERE profile = ? AND vacancy_id = ?",
            (profile, vacancy_id),
        )
        row = cur.fetchone()
        return int(row[0]) if row else 0

    def mark_unavailable(self, profile: str, vacancy_id: str) -> None:
        self._conn.execute(
            "UPDATE queue SET unavailable = 1 WHERE profile = ? AND vacancy_id = ?",
            (profile, vacancy_id),
        )
        self._conn.commit()
        self.log_event(profile, "expired")

    def enrich_row(
        self, profile: str, vacancy_id: str, body: str, published_at: str | None,
        embedding: bytes, employer: str = "",
    ) -> None:
        self._conn.execute(
            "UPDATE queue SET body = ?, published_at = ?, embedding = ?, enriched = 1 "
            "WHERE profile = ? AND vacancy_id = ?",
            (body, published_at, embedding, profile, vacancy_id),
        )
        if not employer:
            self._conn.commit()
            return
        self._conn.execute(
            "UPDATE queue SET employer = ? WHERE profile = ? AND vacancy_id = ?",
            (employer, profile, vacancy_id),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT title FROM queue WHERE profile = ? AND vacancy_id = ?",
            (profile, vacancy_id),
        ).fetchone()
        if row is not None:
            self._collapse_group(profile, employer, row[0])

    _UNENRICHED_WHERE = (
        "q.profile = ? AND q.enriched = 0 AND q.unavailable = 0 "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM applications a "
        "  WHERE a.vacancy_id = q.vacancy_id AND a.profile = q.profile"
        ")"
    )

    def unenriched_count(self, profile: str) -> int:
        cur = self._conn.execute(
            f"SELECT COUNT(*) FROM queue q WHERE {self._UNENRICHED_WHERE}",
            (profile,),
        )
        return int(cur.fetchone()[0])

    def pool_total(self, profile: str) -> int:
        """Вся база вакансий профиля (пул целиком, включая обогащённые и снятые)."""
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM queue WHERE profile = ?", (profile,)
        )
        return int(cur.fetchone()[0])

    def found_today(self, profile: str) -> int:
        """Сколько вакансий добавлено в пул профиля сегодня (по дате первой находки)."""
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM queue "
            "WHERE profile = ? AND date(found_at) = date('now','localtime')",
            (profile,),
        )
        return int(cur.fetchone()[0])

    def enriched_today(self, profile: str) -> int:
        """Сколько вакансий профиля обогащено сегодня (по событиям enriched)."""
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM events "
            "WHERE profile = ? AND kind = 'enriched' "
            "AND date(ts) = date('now','localtime')",
            (profile,),
        )
        return int(cur.fetchone()[0])

    def queue_counts(self, profile: str) -> dict[str, int]:
        cur = self._conn.execute(
            "SELECT group_name, COUNT(*) FROM queue WHERE profile = ? GROUP BY group_name",
            (profile,),
        )
        return {row[0]: int(row[1]) for row in cur.fetchall()}

    _EVENT_KINDS = (
        "applied", "reply", "captcha", "form_filled", "http_403", "expired", "enriched",
    )

    def log_event(self, profile: str, kind: str) -> None:
        self._conn.execute(
            "INSERT INTO events(profile, kind) VALUES (?, ?)", (profile, kind)
        )
        self._conn.commit()

    def count_events(self, profile: str, since: str | None) -> dict:
        out = {k: {"turn": 0, "total": 0} for k in self._EVENT_KINDS}
        for kind, total in self._conn.execute(
            "SELECT kind, COUNT(*) FROM events WHERE profile = ? GROUP BY kind", (profile,)
        ):
            if kind in out:
                out[kind]["total"] = int(total)
        if since is None:
            for k in out:
                out[k]["turn"] = out[k]["total"]
            return out
        for kind, turn in self._conn.execute(
            "SELECT kind, COUNT(*) FROM events WHERE profile = ? AND ts >= ? GROUP BY kind",
            (profile, since),
        ):
            if kind in out:
                out[kind]["turn"] = int(turn)
        return out

    def set_top(self, profile: str, titles: list[str], ranked: int = 0) -> None:
        self._conn.execute(
            "INSERT INTO profile_meta(profile, top_json, ranked_count, updated_at) "
            "VALUES (?, ?, ?, datetime('now','localtime')) "
            "ON CONFLICT(profile) DO UPDATE SET "
            "top_json = excluded.top_json, ranked_count = excluded.ranked_count, "
            "updated_at = excluded.updated_at",
            (profile, json.dumps(titles, ensure_ascii=False), int(ranked)),
        )
        self._conn.commit()

    def get_ranked_count(self, profile: str) -> int:
        row = self._conn.execute(
            "SELECT ranked_count FROM profile_meta WHERE profile = ?", (profile,)
        ).fetchone()
        return int(row[0]) if row else 0

    def set_unjudged_shortlist(self, profile: str, count: int) -> None:
        """Сколько в ШОРТЛИСТЕ вакансий без вердикта судьи — то есть сколько работы
        реально осталось судье. Пишет тот, кто шортлист посчитал (фаза откликов и
        проход судейства); summary отдаёт это число виджету, чтобы тот не гонял
        судейство вхолостую (см. unjudged_count — там весь пул, и он не сходится
        к нулю никогда).
        """
        self._conn.execute(
            "INSERT INTO profile_meta(profile, unjudged_shortlist, updated_at) "
            "VALUES (?, ?, datetime('now','localtime')) "
            "ON CONFLICT(profile) DO UPDATE SET "
            "unjudged_shortlist = excluded.unjudged_shortlist, "
            "updated_at = excluded.updated_at",
            (profile, max(0, int(count))),
        )
        self._conn.commit()

    def get_unjudged_shortlist(self, profile: str) -> int:
        row = self._conn.execute(
            "SELECT unjudged_shortlist FROM profile_meta WHERE profile = ?", (profile,)
        ).fetchone()
        return int(row[0]) if row else 0

    def get_top(self, profile: str) -> list[str]:
        row = self._conn.execute(
            "SELECT top_json FROM profile_meta WHERE profile = ?", (profile,)
        ).fetchone()
        if not row or not row[0]:
            return []
        try:
            return list(json.loads(row[0]))
        except (ValueError, TypeError):
            return []

    def mark_scan_run(self, profile: str) -> None:
        self._conn.execute(
            "INSERT INTO scan_runs(profile, ran_on, ran_at) "
            "VALUES (?, date('now','localtime'), datetime('now','localtime'))",
            (profile,),
        )
        self._conn.commit()

    def scans_today(self, profile: str) -> int:
        """Сколько сканов профиль отработал за сегодня (для лимита N в сутки)."""
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM scan_runs "
            "WHERE profile = ? AND ran_on = date('now','localtime')",
            (profile,),
        )
        return int(cur.fetchone()[0])

    def scan_age_minutes(self, profile: str) -> int | None:
        """Минут с последнего скана профиля; None — не сканировали ни разу."""
        row = self._conn.execute(
            "SELECT CAST((julianday('now','localtime') - julianday(MAX(ran_at))) * 1440 "
            "AS INTEGER) FROM scan_runs WHERE profile = ?",
            (profile,),
        ).fetchone()
        return None if not row or row[0] is None else max(0, int(row[0]))

    def last_scan_date(self, profile: str) -> str | None:
        row = self._conn.execute(
            "SELECT MAX(ran_on) FROM scan_runs WHERE profile = ?", (profile,)
        ).fetchone()
        if row and row[0] is not None:
            return row[0]
        row = self._conn.execute(
            "SELECT date(MAX(found_at)) FROM queue WHERE profile = ?", (profile,)
        ).fetchone()
        return row[0] if row else None

    def new_by_group(self, profile: str, group_names: list[str]) -> list[dict]:
        counts = {
            row[0]: int(row[1]) for row in self._conn.execute(
                f"SELECT q.group_name, COUNT(*) FROM queue q "
                f"WHERE {self._UNENRICHED_WHERE} GROUP BY q.group_name",
                (profile,),
            )
        }
        return [{"name": g, "new": counts.get(g, 0)} for g in group_names]

    def summary_payload(
        self, profile: str, since: str | None, group_names: list[str], daily_limit: int
    ) -> dict:
        counts = self.count_events(profile, since)
        now = self._conn.execute("SELECT datetime('now','localtime')").fetchone()[0]
        return {
            "applied": counts["applied"],
            "replies": counts["reply"],
            "captcha": counts["captcha"],
            "forms": counts["form_filled"],
            "http_403": counts["http_403"],
            "expired": counts["expired"],
            "groups": self.new_by_group(profile, group_names),
            "unenriched": self.unenriched_count(profile),
            "unjudged": self.get_unjudged_shortlist(profile),
            "unjudged_pool": self.unjudged_count(profile),
            "pool_total": self.pool_total(profile),
            "found_today": self.found_today(profile),
            "enriched_today": self.enriched_today(profile),
            "last_scan_date": self.last_scan_date(profile),
            "scans_today": self.scans_today(profile),
            "scan_age_min": self.scan_age_minutes(profile),
            "top": self.get_top(profile),
            "ranked": self.get_ranked_count(profile),
            "applied_today": self.applied_today(profile),
            "daily_limit": daily_limit,
            "updated_at": now,
        }

    def record_notify_target(self, tg_message_id: int, profile: str, chat_id: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO notify_targets(tg_message_id, profile, chat_id) "
            "VALUES (?, ?, ?)",
            (int(tg_message_id), profile, str(chat_id)),
        )
        self._conn.commit()

    def notify_target(self, tg_message_id: int) -> tuple[str, str] | None:
        row = self._conn.execute(
            "SELECT profile, chat_id FROM notify_targets WHERE tg_message_id = ?",
            (int(tg_message_id),),
        ).fetchone()
        return (row[0], row[1]) if row else None

    def enqueue_reply(self, update_id: int, profile: str, chat_id: str, text: str) -> bool:
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO pending_replies(update_id, profile, chat_id, text) "
            "VALUES (?, ?, ?, ?)",
            (int(update_id), profile, str(chat_id), text),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def pending_replies(self, profile: str | None = None) -> list[PendingReply]:
        sql = "SELECT update_id, profile, chat_id, text, attempts FROM pending_replies"
        params: tuple = ()
        if profile is not None:
            sql += " WHERE profile = ?"
            params = (profile,)
        sql += " ORDER BY update_id"
        return [PendingReply(*r) for r in self._conn.execute(sql, params).fetchall()]

    def mark_reply_delivered(self, update_id: int) -> None:
        row = self._conn.execute(
            "SELECT chat_id FROM pending_replies WHERE update_id = ?", (int(update_id),)
        ).fetchone()
        if row:
            self.mark_notify_answered(row[0])
        self._conn.execute(
            "DELETE FROM pending_replies WHERE update_id = ?", (int(update_id),)
        )
        self._conn.commit()

    def mark_notify_answered(self, chat_id: str) -> None:
        """Погасить пинги по чату: вопрос закрыт, человек больше не нужен."""
        self._conn.execute(
            "UPDATE notify_targets SET answered_at = datetime('now','localtime') "
            "WHERE chat_id = ? AND answered_at IS NULL",
            (str(chat_id),),
        )
        self._conn.commit()

    def pending_notify_chats(self) -> list[PendingChat]:
        """Чаты, которые ждут моего ответа: по строке на чат, свежие сверху."""
        rows = self._conn.execute(
            "SELECT t.profile, t.chat_id, c.employer, c.title "
            "FROM notify_targets t LEFT JOIN chats c ON c.chat_id = t.chat_id "
            "WHERE t.answered_at IS NULL "
            f"AND (c.state IS NULL OR c.state IN ({', '.join('?' * len(_NEEDS_USER_STATES))})) "
            "GROUP BY t.profile, t.chat_id "
            "ORDER BY MAX(t.created_at) DESC, MAX(t.tg_message_id) DESC",
            _NEEDS_USER_STATES,
        ).fetchall()
        return [PendingChat(r[0], r[1], r[2] or "", r[3] or "") for r in rows]

    def bump_reply_attempts(self, update_id: int) -> int:
        self._conn.execute(
            "UPDATE pending_replies SET attempts = attempts + 1 WHERE update_id = ?",
            (int(update_id),),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT attempts FROM pending_replies WHERE update_id = ?", (int(update_id),)
        ).fetchone()
        return int(row[0]) if row else 0

    def tg_offset(self) -> int:
        row = self._conn.execute("SELECT offset FROM tg_state WHERE id = 0").fetchone()
        return int(row[0]) if row else 0

    def set_tg_offset(self, value: int) -> None:
        self._conn.execute(
            "INSERT INTO tg_state(id, offset) VALUES (0, ?) "
            "ON CONFLICT(id) DO UPDATE SET offset = excluded.offset",
            (int(value),),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
