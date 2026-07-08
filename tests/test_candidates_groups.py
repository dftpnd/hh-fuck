"""candidates_for: профиль берёт из пула только вакансии своих групп (allow-list).

Причина: пул общий на все группы поиска. Без фильтра фулстак-профиль ранжировал
ВЕСЬ пул и откликался на чужое (напр. «Lead Go Developer» из группы Backend Go).
Список групп профиля отсекает чужие группы ещё на выборке кандидатов.
"""
from autopilot.store import Store


def _seed(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("Backend Go", "1", "Lead Go Developer", "u1", "go go go")
    store.enqueue("Fullstack Node.js", "2", "Fullstack Node.js dev", "u2", "node react")
    store.enqueue("Frontend React", "3", "React dev", "u3", "react")
    return store


def _titles(rows):
    return {r[2] for r in rows}


def test_no_groups_returns_all(tmp_path):
    """Пустой/None allow-list — обратная совместимость: весь пул профиля."""
    store = _seed(tmp_path)
    assert _titles(store.candidates_for("fullstack")) == {
        "Lead Go Developer", "Fullstack Node.js dev", "React dev"
    }
    assert _titles(store.candidates_for("fullstack", None)) == {
        "Lead Go Developer", "Fullstack Node.js dev", "React dev"
    }


def test_groups_filter_excludes_foreign(tmp_path):
    """С allow-list профиль видит только вакансии своих групп — Go отсекается."""
    store = _seed(tmp_path)
    rows = store.candidates_for("fullstack", ["Fullstack Node.js", "Frontend React"])
    assert _titles(rows) == {"Fullstack Node.js dev", "React dev"}


def test_empty_list_is_all_not_nothing(tmp_path):
    """Пустой список трактуем как «все группы», а не «ни одной» (безопасный дефолт)."""
    store = _seed(tmp_path)
    assert len(store.candidates_for("fullstack", [])) == 3
