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


def test_every_scan_run_is_counted(tmp_path):
    store = Store(tmp_path / "t.db")
    store.mark_scan_run("back")
    store.mark_scan_run("back")
    rows = store._conn.execute(
        "SELECT COUNT(*) FROM scan_runs WHERE profile='back'"
    ).fetchone()[0]
    assert rows == 2
    assert store.scans_today("back") == 2
    assert store.last_scan_date("back") == _today(store)
    store.close()


def test_scan_age_minutes(tmp_path):
    store = Store(tmp_path / "t.db")
    assert store.scan_age_minutes("back") is None
    store.mark_scan_run("back")
    assert store.scan_age_minutes("back") == 0
    store._conn.execute(
        "UPDATE scan_runs SET ran_at = datetime('now','localtime','-90 minutes') "
        "WHERE profile='back'"
    )
    store._conn.commit()
    assert 89 <= store.scan_age_minutes("back") <= 91
    store.close()


def test_migrates_old_one_run_per_day_table(tmp_path):
    import sqlite3

    db = tmp_path / "t.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE scan_runs (profile TEXT NOT NULL, ran_on TEXT NOT NULL, "
        "PRIMARY KEY (profile, ran_on));"
        "INSERT INTO scan_runs(profile, ran_on) VALUES ('back', '2001-02-03');"
    )
    conn.commit()
    conn.close()

    store = Store(db)
    assert store.last_scan_date("back") == "2001-02-03"
    assert store.scans_today("back") == 0
    store.mark_scan_run("back")
    assert store.scans_today("back") == 1
    store.close()


def test_scan_runs_isolated_per_profile(tmp_path):
    store = Store(tmp_path / "t.db")
    store.mark_scan_run("back")
    assert store.last_scan_date("llm") is None
    store.close()
