"""Схлопывание клонов вакансии в одну строку пула.

Работодатель клонирует одну вакансию по городам: одинаковые (employer, title),
разные vacancy_id. Раньше все копии попадали в пул, обогащались по отдельности и
откликались в разные дни. Теперь клон не кладём в пул (enqueue), а уже забитый пул
схлопываем разово при старте Store: на каждый (employer, title) — один представитель.
"""
import sqlite3

from autopilot.store import Store


def _queue_ids(store):
    return {r[0] for r in store.candidates_for("p")}


def _all_queue_ids(store):
    return {r[0] for r in store._conn.execute("SELECT vacancy_id FROM queue")}


def test_enqueue_skips_clone_same_employer_title(tmp_path):
    store = Store(tmp_path / "t.db")
    assert store.enqueue("p", "Rust", "1", "Backend Engineer", "u1", "b", employer="Nitka")
    assert not store.enqueue(
        "p", "Rust", "2", "Backend Engineer", "u2", "b2", employer="Nitka"
    )
    assert _queue_ids(store) == {"1"}


def test_enqueue_clone_key_ignores_case_and_space(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Backend Engineer", "u1", "b", employer="Nitka")
    assert not store.enqueue(
        "p", "Rust", "2", "  backend   engineer ", "u2", "b2", employer=" NITKA "
    )
    assert _queue_ids(store) == {"1"}


def test_enqueue_keeps_same_title_different_employer(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Backend Engineer", "u1", "b", employer="Nitka")
    assert store.enqueue(
        "p", "Rust", "2", "Backend Engineer", "u2", "b2", employer="СП Солюшен"
    )
    assert _queue_ids(store) == {"1", "2"}


def test_enqueue_keeps_same_employer_different_title(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Backend Engineer", "u1", "b", employer="Nitka")
    assert store.enqueue(
        "p", "Rust", "2", "Frontend developer", "u2", "b2", employer="Nitka"
    )
    assert _queue_ids(store) == {"1", "2"}


def test_enqueue_no_collapse_without_employer(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Аноним", "u1", "b")
    assert store.enqueue("p", "Rust", "2", "Аноним", "u2", "b2")
    assert _queue_ids(store) == {"1", "2"}


def _seed_polluted(db):
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE queue (
            vacancy_id TEXT PRIMARY KEY, group_name TEXT NOT NULL,
            title TEXT, url TEXT, body TEXT, embedding BLOB,
            published_at TEXT, employer TEXT,
            enriched INTEGER NOT NULL DEFAULT 0,
            found_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE applications (
            profile TEXT NOT NULL DEFAULT 'fullstack', vacancy_id TEXT NOT NULL,
            title TEXT, url TEXT, status TEXT NOT NULL, letter TEXT,
            created_at TEXT DEFAULT (datetime('now','localtime')),
            PRIMARY KEY (profile, vacancy_id)
        );
        """
    )
    return conn


def test_startup_collapses_existing_clones(tmp_path):
    db = tmp_path / "polluted.db"
    conn = _seed_polluted(db)
    for vid, fa in [("1", "2026-07-01"), ("2", "2026-07-05"), ("3", "2026-07-03")]:
        conn.execute(
            "INSERT INTO queue(vacancy_id, group_name, title, employer, found_at) "
            "VALUES (?, 'g', 'Frontend developer', 'Nitka', ?)",
            (vid, fa),
        )
    conn.commit()
    conn.close()

    store = Store(db)
    assert _all_queue_ids(store) == {"2"}


def test_startup_collapse_prefers_applied_representative(tmp_path):
    db = tmp_path / "polluted.db"
    conn = _seed_polluted(db)
    for vid, fa in [("1", "2026-07-01"), ("2", "2026-07-05"), ("3", "2026-07-03")]:
        conn.execute(
            "INSERT INTO queue(vacancy_id, group_name, title, employer, found_at) "
            "VALUES (?, 'g', 'Frontend developer', 'Nitka', ?)",
            (vid, fa),
        )
    conn.execute(
        "INSERT INTO applications(profile, vacancy_id, title, url, status) "
        "VALUES ('fullstack', '1', 'Frontend developer', 'u1', 'applied')"
    )
    conn.commit()
    conn.close()

    store = Store(db)
    ids = {r[0] for r in store._conn.execute("SELECT vacancy_id FROM queue")}
    assert ids == {"1"}
    assert store.candidates_for("fullstack") == []


def test_startup_collapse_prefers_enriched_over_bare(tmp_path):
    db = tmp_path / "polluted.db"
    conn = _seed_polluted(db)
    conn.execute(
        "INSERT INTO queue(vacancy_id, group_name, title, employer, enriched, found_at) "
        "VALUES ('1', 'g', 'Frontend developer', 'Nitka', 0, '2026-07-09')"
    )
    conn.execute(
        "INSERT INTO queue(vacancy_id, group_name, title, employer, enriched, found_at) "
        "VALUES ('2', 'g', 'Frontend developer', 'Nitka', 1, '2026-07-01')"
    )
    conn.commit()
    conn.close()

    store = Store(db)
    assert _all_queue_ids(store) == {"2"}


def test_startup_collapse_leaves_distinct_vacancies(tmp_path):
    db = tmp_path / "polluted.db"
    conn = _seed_polluted(db)
    conn.execute(
        "INSERT INTO queue(vacancy_id, group_name, title, employer) "
        "VALUES ('1', 'g', 'Frontend developer', 'Nitka')"
    )
    conn.execute(
        "INSERT INTO queue(vacancy_id, group_name, title, employer) "
        "VALUES ('2', 'g', 'ML Engineer', 'Nitka')"
    )
    conn.execute(
        "INSERT INTO queue(vacancy_id, group_name, title) "
        "VALUES ('3', 'g', 'Аноним')"
    )
    conn.commit()
    conn.close()

    store = Store(db)
    assert _all_queue_ids(store) == {"1", "2", "3"}


def test_enrich_collapses_clone_revealed_by_employer(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "g", "1", "Backend Engineer", "u1", "b1")
    store.enqueue("p", "g", "2", "Backend Engineer", "u2", "b2")
    assert _all_queue_ids(store) == {"1", "2"}

    store.enrich_row("p", "1", "full1", "2026-07-10", b"v1", employer="Nitka")
    store.enrich_row("p", "2", "full2", "2026-07-11", b"v2", employer="Nitka")

    assert _all_queue_ids(store) == {"1"}


def test_enrich_keeps_applied_representative(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "g", "1", "Backend Engineer", "u1", "b1")
    store.enqueue("p", "g", "2", "Backend Engineer", "u2", "b2")
    store.record_application("p", "1", "Backend Engineer", "u1", "applied", "письмо")

    store.enrich_row("p", "1", "full1", "2026-07-10", b"v1", employer="Nitka")
    store.enrich_row("p", "2", "full2", "2026-07-11", b"v2", employer="Nitka")

    assert _all_queue_ids(store) == {"1"}


def test_enrich_unique_employer_keeps_row(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "g", "1", "Backend Engineer", "u1", "b1")
    store.enrich_row("p", "1", "full1", "2026-07-10", b"v1", employer="Nitka")
    assert _all_queue_ids(store) == {"1"}


def test_enrich_without_employer_keeps_row(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "g", "1", "Backend Engineer", "u1", "b1")
    store.enrich_row("p", "1", "full1", "2026-07-10", b"v1", employer="")
    assert _all_queue_ids(store) == {"1"}
