from autopilot.store import Store


def _today(store):
    return store._conn.execute("SELECT date('now','localtime')").fetchone()[0]


def test_mark_scan_run_sets_today_without_queue_rows(tmp_path):
    store = Store(tmp_path / "t.db")
    store.mark_scan_run("back")
    assert store.last_scan_date("back") == _today(store)
    store.close()


def test_last_scan_date_falls_back_to_queue_when_no_runs(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("back", "Backend Go", "a", "Go dev", "u", "body")
    store._conn.execute(
        "UPDATE queue SET found_at = '2001-02-03 10:00:00' "
        "WHERE profile='back' AND vacancy_id='a'"
    )
    store._conn.commit()
    assert store.last_scan_date("back") == "2001-02-03"
    store.close()


def test_mark_scan_run_idempotent_per_day(tmp_path):
    store = Store(tmp_path / "t.db")
    store.mark_scan_run("back")
    store.mark_scan_run("back")
    rows = store._conn.execute(
        "SELECT COUNT(*) FROM scan_runs WHERE profile='back'"
    ).fetchone()[0]
    assert rows == 1
    assert store.last_scan_date("back") == _today(store)
    store.close()


def test_scan_runs_isolated_per_profile(tmp_path):
    store = Store(tmp_path / "t.db")
    store.mark_scan_run("back")
    assert store.last_scan_date("llm") is None
    store.close()
