from autopilot.store import Store


def _seed(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("fullstack", "Backend Go", "1", "Lead Go Developer", "u1", "go go go")
    store.enqueue("fullstack", "Fullstack Node.js", "2", "Fullstack Node.js dev", "u2", "node react")
    store.enqueue("frontend", "Frontend React", "3", "React dev", "u3", "react")
    return store


def _titles(rows):
    return {r[2] for r in rows}


def test_candidates_for_returns_only_own_profile_rows(tmp_path):
    store = _seed(tmp_path)
    assert _titles(store.candidates_for("fullstack")) == {
        "Lead Go Developer", "Fullstack Node.js dev",
    }


def test_candidates_for_excludes_foreign_profile(tmp_path):
    store = _seed(tmp_path)
    rows = store.candidates_for("frontend")
    assert _titles(rows) == {"React dev"}


def test_candidates_for_unknown_profile_is_empty(tmp_path):
    store = _seed(tmp_path)
    assert store.candidates_for("ml") == []
