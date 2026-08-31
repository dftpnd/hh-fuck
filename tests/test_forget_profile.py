"""Полное удаление профиля из БД: пул, отклики, счётчики, служебные строки.

Профиль живёт в семи таблицах с колонкой profile. Забыть его наполовину значит
оставить в базе мусор, который всплывёт при возврате профиля (дедуп откликов
воскреснет, счётчики виджета соврут).
"""
from autopilot.store import Store


def _seed(store, profile):
    store.enqueue(profile, "Группа", "1", "Вакансия", "u1", "тело")
    store.record_application(profile, "2", "Отклик", "u2", "applied", "письмо")
    store.log_event(profile, "enriched")
    store.set_top(profile, ["Вакансия"], 1)
    store.mark_scan_run(profile)


def test_forget_removes_every_trace(tmp_path):
    store = Store(tmp_path / "t.db")
    _seed(store, "analyst")

    removed = store.forget_profile("analyst")

    assert removed["queue"] == 1 and removed["applications"] == 1
    assert store.candidates_for("analyst") == []
    assert store.pool_total("analyst") == 0
    assert store.stats("analyst") == {}
    for table in ("queue", "applications", "events", "profile_meta", "scan_runs"):
        left = store._conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE profile = ?", ("analyst",)
        ).fetchone()[0]
        assert left == 0, table


def test_forget_touches_only_named_profile(tmp_path):
    store = Store(tmp_path / "t.db")
    _seed(store, "analyst")
    _seed(store, "fullstack")

    store.forget_profile("analyst")

    assert store.pool_total("fullstack") == 1
    assert store.stats("fullstack") == {"applied": 1}


def test_forget_unknown_profile_is_zero(tmp_path):
    store = Store(tmp_path / "t.db")
    assert sum(store.forget_profile("нет такого").values()) == 0
