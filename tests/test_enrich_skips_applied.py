"""Обогащение не тратит браузер на вакансии, на которые профиль уже откликался.

Отработанность помечается записью в applications; enrich-очередь должна её
учитывать так же, как ранжирование (candidates_for), иначе бот заново открывает
в браузере уже отработанную вакансию.
"""
from autopilot.store import Store


def test_enrich_queue_excludes_applied(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Ещё не трогали", "u1", "rust")
    store.enqueue("p", "Rust", "2", "Уже откликнулись", "u2", "rust")
    store.record_application("p", "2", "Уже откликнулись", "u2", "applied", None)
    rows = store.candidates_to_enrich("p", 100)
    assert [r[0] for r in rows] == ["1"]


def test_enrich_queue_excludes_all_terminal_statuses(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Свежая", "u1", "rust")
    store.enqueue("p", "Rust", "2", "failed", "u2", "rust")
    store.enqueue("p", "Rust", "3", "questions", "u3", "rust")
    store.record_application("p", "2", "failed", "u2", "failed", None)
    store.record_application("p", "3", "questions", "u3", "questions", None)
    rows = store.candidates_to_enrich("p", 100)
    assert [r[0] for r in rows] == ["1"]


def test_enrich_queue_dedup_is_per_profile(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Общая вакансия", "u1", "rust")
    store.enqueue("q", "Rust", "1", "Общая вакансия", "u1", "rust")
    store.record_application("p", "1", "Общая вакансия", "u1", "applied", None)
    assert store.candidates_to_enrich("p", 100) == []
    assert [r[0] for r in store.candidates_to_enrich("q", 100)] == ["1"]


def test_unenriched_counts_exclude_applied(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Свежая", "u1", "rust")
    store.enqueue("p", "Rust", "2", "Отработанная", "u2", "rust")
    store.record_application("p", "2", "Отработанная", "u2", "applied", None)
    assert store.unenriched_count("p") == 1
    assert {g["name"]: g["new"] for g in store.new_by_group("p", ["Rust"])} == {"Rust": 1}
