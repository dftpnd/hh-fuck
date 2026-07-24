from autopilot.store import Store


def test_summary_payload_shape(tmp_path):
    store = Store(tmp_path / "autopilot.db")
    store.enqueue("back", "Backend Go", "a", "Go dev", "u", "body")
    store.enqueue("back", "Rust разработчик", "b", "Rust dev", "u", "body")
    store.log_event("back", "applied")
    store.set_top("back", ["Go dev"])
    p = store.summary_payload(
        "back", since=None, group_names=["Backend Go", "Rust разработчик"], daily_limit=200
    )
    assert p["applied"]["total"] == 1
    assert {g["name"]: g["new"] for g in p["groups"]} == {"Backend Go": 1, "Rust разработчик": 1}
    assert p["unenriched"] == 2
    assert p["top"] == ["Go dev"]
    assert p["daily_limit"] == 200
    assert "captcha" in p and "expired" in p
    store.close()
