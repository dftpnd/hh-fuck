from autopilot.store import Store


def test_candidates_for_excludes_unavailable(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("Rust", "1", "Доступная", "u1", "rust")
    store.enqueue("Rust", "2", "Снятая", "u2", "rust")
    store.mark_unavailable("2")
    rows = store.candidates_for("p")
    assert [r[0] for r in rows] == ["1"]
