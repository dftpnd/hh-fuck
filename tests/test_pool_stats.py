"""Сводка пула профиля: вся база, найдено сегодня, обогащено сегодня.

Кнопки групп показывают лишь остаток необогащённых (тает по мере обогащения),
поэтому по ним не видно ни размера базы, ни дневного притока/обогащения.
"""
from autopilot.store import Store


def _vec():
    return b""


def test_pool_total_counts_all_rows(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("back", "Backend Go", "a", "Go dev", "u", "body")
    store.enqueue("back", "Rust разработчик", "b", "Rust dev", "u", "body")
    store.enqueue("llm", "LLM инженер", "c", "LLM dev", "u", "body")
    assert store.pool_total("back") == 2
    assert store.pool_total("llm") == 1
    store.close()


def test_found_today_counts_only_today(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("back", "Backend Go", "a", "Go dev", "u", "body")
    store._conn.execute(
        "UPDATE queue SET found_at = '2000-01-01 00:00:00' "
        "WHERE profile='back' AND vacancy_id='a'"
    )
    store._conn.commit()
    store.enqueue("back", "Backend Go", "b", "Go dev 2", "u", "body")
    assert store.found_today("back") == 1
    store.close()


def test_enriched_today_from_events(tmp_path):
    store = Store(tmp_path / "t.db")
    store.log_event("back", "enriched")
    store.log_event("back", "enriched")
    store._conn.execute(
        "INSERT INTO events(profile, kind, ts) VALUES ('back','enriched','2000-01-01 00:00:00')"
    )
    store._conn.commit()
    assert store.enriched_today("back") == 2
    store.close()


def test_summary_payload_has_pool_stats(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("back", "Backend Go", "a", "Go dev", "u", "body")
    store.enqueue("back", "Rust разработчик", "b", "Rust dev", "u", "body")
    store.log_event("back", "enriched")
    p = store.summary_payload(
        "back", since=None, group_names=["Backend Go", "Rust разработчик"], daily_limit=200
    )
    assert p["pool_total"] == 2
    assert p["found_today"] == 2
    assert p["enriched_today"] == 1
    store.close()


def test_ranked_count_snapshot_in_summary(tmp_path):
    store = Store(tmp_path / "t.db")
    store.set_top("back", ["Go dev", "Rust dev"], ranked=17)
    p = store.summary_payload("back", since=None, group_names=[], daily_limit=200)
    assert p["ranked"] == 17
    assert p["top"] == ["Go dev", "Rust dev"]
    empty = store.summary_payload("llm", since=None, group_names=[], daily_limit=200)
    assert empty["ranked"] == 0
    store.close()
