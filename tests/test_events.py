from autopilot.store import Store

KINDS = ["applied", "reply", "captcha", "form_filled", "http_403", "expired"]


def test_log_and_count(tmp_path):
    store = Store(tmp_path / "autopilot.db")
    store.log_event("back", "applied")
    store.log_event("back", "applied")
    store.log_event("back", "captcha")
    store.log_event("llm", "applied")
    counts = store.count_events("back", since=None)
    assert counts["applied"]["total"] == 2
    assert counts["captcha"]["total"] == 1
    assert counts["applied"]["turn"] == 2
    assert all(k in counts for k in KINDS)
    assert store.count_events("llm", None)["applied"]["total"] == 1
    store.close()


def test_mark_unavailable_logs_expired(tmp_path):
    store = Store(tmp_path / "autopilot.db")
    store.enqueue("back", "Backend Go", "a", "Go dev", "u", "body")
    store.mark_unavailable("back", "a")
    assert store.count_events("back", None)["expired"]["total"] == 1
    store.close()


def test_top_snapshot_roundtrip(tmp_path):
    store = Store(tmp_path / "autopilot.db")
    store.set_top("back", ["Go dev", "Rust dev"])
    assert store.get_top("back") == ["Go dev", "Rust dev"]
    store.set_top("back", ["Only one"])
    assert store.get_top("back") == ["Only one"]
    assert store.get_top("llm") == []
    store.close()


def test_turn_window_by_since(tmp_path):
    store = Store(tmp_path / "autopilot.db")
    store._conn.execute(
        "INSERT INTO events(profile, kind, ts) VALUES ('back','applied','2000-01-01 00:00:00')"
    )
    store._conn.commit()
    store.log_event("back", "applied")
    counts = store.count_events("back", since="2020-01-01 00:00:00")
    assert counts["applied"]["total"] == 2
    assert counts["applied"]["turn"] == 1
    store.close()
