import sqlite3
from pathlib import Path

from autopilot.store import Store


def _legacy_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE queue (
            vacancy_id TEXT PRIMARY KEY,
            group_name TEXT NOT NULL,
            title TEXT, url TEXT, body TEXT, embedding BLOB,
            published_at TEXT, employer TEXT,
            enriched INTEGER NOT NULL DEFAULT 0,
            unavailable INTEGER NOT NULL DEFAULT 0,
            found_at TEXT DEFAULT (datetime('now','localtime'))
        );
        INSERT INTO queue(vacancy_id, group_name, title) VALUES ('v1', 'Backend Go', 'Go dev');
        """
    )
    conn.commit()
    conn.close()


def test_migration_adds_profile_and_backfills_fullstack(tmp_path):
    db = tmp_path / "autopilot.db"
    _legacy_db(db)
    store = Store(db)
    cols = {r[1] for r in store._conn.execute("PRAGMA table_info(queue)")}
    assert "profile" in cols
    row = store._conn.execute(
        "SELECT profile FROM queue WHERE vacancy_id = 'v1'"
    ).fetchone()
    assert row[0] == "fullstack"
    store.close()


def test_same_vacancy_two_profiles_two_rows(tmp_path):
    store = Store(tmp_path / "autopilot.db")
    assert store.enqueue("back", "Backend Go", "v9", "t", "u", "body") is True
    assert store.enqueue("llm", "LLM инженер", "v9", "t", "u", "body") is True
    n = store._conn.execute("SELECT COUNT(*) FROM queue WHERE vacancy_id='v9'").fetchone()[0]
    assert n == 2
    store.close()


def test_candidates_and_counts_isolated_by_profile(tmp_path):
    store = Store(tmp_path / "autopilot.db")
    store.enqueue("back", "Backend Go", "a", "Go dev", "u", "body")
    store.enqueue("llm", "LLM инженер", "b", "LLM eng", "u", "body")
    store._conn.execute("UPDATE queue SET enriched = 1")
    store._conn.commit()
    back = store.candidates_for("back")
    assert {r[0] for r in back} == {"a"}
    assert store.queue_counts("llm") == {"LLM инженер": 1}
    assert store.unenriched_count("back") == 0
    store.close()


def test_mark_unavailable_scoped(tmp_path):
    store = Store(tmp_path / "autopilot.db")
    store.enqueue("back", "Backend Go", "a", "Go dev", "u", "body")
    store.enqueue("llm", "LLM инженер", "a", "Go dev", "u", "body")
    store.mark_unavailable("back", "a")
    assert store._conn.execute(
        "SELECT unavailable FROM queue WHERE profile='back' AND vacancy_id='a'"
    ).fetchone()[0] == 1
    assert store._conn.execute(
        "SELECT unavailable FROM queue WHERE profile='llm' AND vacancy_id='a'"
    ).fetchone()[0] == 0
    store.close()
