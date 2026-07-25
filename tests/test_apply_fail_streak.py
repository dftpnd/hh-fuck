"""Защита пула от системных сбоев отклика.

24.07 hh перестал показывать кнопку отправки (сменилась разметка) — каждый отклик
падал таймаутом, generic-ветка помечала вакансию failed, и за полчаса сгорело 55
лучших кандидатов. Правила:

* SubmitNotFound (кнопка не появилась) — вакансия остаётся в пуле, не failed;
* серия одинаковых сбоев подряд прекращает проход (это разметка/сеть, не вакансии);
* пустой пул — apply_from_queue возвращает None (сигнал фазе завершиться),
  дневной лимит — 0 (виджет ротирует по applied_today).
"""
import asyncio
from types import SimpleNamespace

import numpy as np

from autopilot import embed
from autopilot.site.base import SubmitNotFound
from autopilot.store import Store
from autopilot.tasks.listings import _FAIL_STREAK_LIMIT, ListingHunter


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def _hunter(store, daily_limit=200):
    flt = SimpleNamespace(daily_limit=daily_limit, max_per_run=42)
    return ListingHunter(
        adapter=None, brain=None, store=store, guard=None, prompts=None,
        flt=flt, reviewer=None, answerer=None, embedder=_StubEmbedder(),
        profile="p", profile_text="резюме",
    )


def _fill_pool(store, n):
    for i in range(1, n + 1):
        store.enqueue("p", "Rust", str(i), f"Вакансия {i}", f"u{i}", "rust", _vec())
        store.enrich_row("p", str(i), "полное описание", "2026-07-01", _vec())


def test_submit_not_found_keeps_vacancy_in_pool(tmp_path):
    store = Store(tmp_path / "t.db")
    _fill_pool(store, 1)
    hunter = _hunter(store)

    async def fake_handle_one(listing):
        raise SubmitNotFound(listing.title)

    hunter._handle_one = fake_handle_one
    asyncio.run(hunter.apply_from_queue())
    assert not store.has_application("p", "1"), "не failed — остаётся в пуле"
    assert [r[0] for r in store.candidates_for("p")] == ["1"]


def test_streak_of_submit_failures_stops_pass(tmp_path):
    store = Store(tmp_path / "t.db")
    _fill_pool(store, _FAIL_STREAK_LIMIT + 5)
    hunter = _hunter(store)
    seen = []

    async def fake_handle_one(listing):
        seen.append(listing.id)
        raise SubmitNotFound(listing.title)

    hunter._handle_one = fake_handle_one
    asyncio.run(hunter.apply_from_queue())
    assert len(seen) == _FAIL_STREAK_LIMIT, "проход прекращён после серии сбоев"


def test_streak_of_generic_failures_stops_pass(tmp_path):
    store = Store(tmp_path / "t.db")
    _fill_pool(store, _FAIL_STREAK_LIMIT + 5)
    hunter = _hunter(store)
    seen = []

    async def fake_handle_one(listing):
        seen.append(listing.id)
        raise RuntimeError("boom")

    hunter._handle_one = fake_handle_one
    asyncio.run(hunter.apply_from_queue())
    assert len(seen) == _FAIL_STREAK_LIMIT
    failed = store.stats("p").get("failed", 0)
    assert failed == _FAIL_STREAK_LIMIT, "сгорела только серия до стопа, не весь пул"


def test_success_resets_streak(tmp_path):
    store = Store(tmp_path / "t.db")
    _fill_pool(store, _FAIL_STREAK_LIMIT * 3)
    hunter = _hunter(store)
    calls = {"n": 0}

    async def fake_handle_one(listing):
        calls["n"] += 1
        if calls["n"] % _FAIL_STREAK_LIMIT == 0:
            return True
        raise SubmitNotFound(listing.title)

    hunter._handle_one = fake_handle_one
    handled = asyncio.run(hunter.apply_from_queue())
    assert handled == _FAIL_STREAK_LIMIT * 3, "успех сбрасывает серию — проход идёт дальше"


def test_empty_pool_returns_none_daily_limit_zero(tmp_path):
    store = Store(tmp_path / "t.db")
    hunter = _hunter(store)
    assert asyncio.run(hunter.apply_from_queue()) is None

    _fill_pool(store, 1)
    store.record_application("p", "1", "Вакансия 1", "u1", "applied", None)
    limited = _hunter(store, daily_limit=1)
    assert asyncio.run(limited.apply_from_queue()) == 0
