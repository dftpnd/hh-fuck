"""Правило «одной компании — один отклик в день».

Причина: работодатели клонируют одну вакансию по городам, и в порядке «по
свежести» бот откликался на все копии подряд. Дедупим по имени компании из пула:
компании, получившие сегодня успешный отклик, до завтра пропускаются.
"""
import sqlite3

from autopilot.store import Store
from autopilot.tasks.listings import company_key


def _seed(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Rust dev (Москва)", "u1", "rust", employer="Рога и Копыта")
    store.enqueue("p", "Rust", "2", "Rust dev (Питер)", "u2", "rust", employer="Рога и Копыта")
    store.enqueue("p", "Rust", "3", "Go dev", "u3", "go", employer="Другая")
    store.enqueue("p", "Rust", "4", "Аноним", "u4", "x")
    return store


def test_employers_applied_today_only_applied_status(tmp_path):
    store = _seed(tmp_path)
    store.record_application("p", "1", "Rust dev (Москва)", "u1", "applied", "письмо")
    store.record_application("p", "3", "Go dev", "u3", "skipped", None)
    store.record_application("p", "4", "Аноним", "u4", "applied", "письмо")
    assert store.employers_applied_today("p") == {"Рога и Копыта"}


def test_employers_applied_today_scoped_to_profile(tmp_path):
    store = _seed(tmp_path)
    store.record_application("other", "1", "Rust dev (Москва)", "u1", "applied", "письмо")
    assert store.employers_applied_today("p") == set()


def test_enqueue_backfills_missing_employer(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Rust dev", "u1", "rust")
    store.enqueue("p", "Rust", "1", "Rust dev", "u1", "rust", employer="Рога и Копыта")
    rows = store.candidates_for("p")
    assert rows[0][7] == "Рога и Копыта"


def test_migration_adds_employer_column(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE queue (
            vacancy_id TEXT PRIMARY KEY,
            group_name TEXT NOT NULL,
            title TEXT, url TEXT, body TEXT,
            found_at TEXT DEFAULT (datetime('now','localtime'))
        );
        INSERT INTO queue(vacancy_id, group_name, title, url, body)
            VALUES ('1', 'Rust', 'Rust dev', 'u1', 'rust');
        """
    )
    conn.commit()
    conn.close()
    store = Store(db)
    rows = store.candidates_for("fullstack")
    assert rows[0][7] is None


def test_company_key_normalizes(tmp_path):
    assert company_key("  Рога   и Копыта ") == company_key("рога и копыта")
    assert company_key(None) == ""
    assert company_key("") == ""
