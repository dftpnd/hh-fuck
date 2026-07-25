"""Фаза откликов завершается (None), когда все кандидаты пула заблокированы на
сегодня — иначе процесс висит, каждые 900с перепроверяя одного непроходимого
кандидата (company-dedup «вернётся завтра»), и ход не идёт дальше.

None отличаем от транзиентного стопа (лимит/капча/LLM): тем нужен sleep+retry.
"""
import asyncio
from types import SimpleNamespace

import numpy as np

from autopilot import embed
from autopilot.store import Store
from autopilot.tasks.listings import ListingHunter


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def _hunter(store):
    flt = SimpleNamespace(daily_limit=200, max_per_run=42)
    return ListingHunter(
        adapter=None, brain=None, store=store, guard=None, prompts=None,
        flt=flt, reviewer=None, answerer=None, embedder=_StubEmbedder(),
        profile="p", profile_text="резюме",
    )


def _enriched(store, vid, title, employer):
    store.enqueue("p", "Rust", vid, title, f"u{vid}", "тело", _vec(), employer=employer)
    store.enrich_row("p", vid, "полное описание", "2026-07-01", _vec(), employer=employer)


def test_all_candidates_company_blocked_returns_none(tmp_path):
    store = Store(tmp_path / "t.db")
    # Компания «Банк» уже получила отклик сегодня…
    _enriched(store, "1", "Аналитик (Москва)", "Банк")
    store.record_application("p", "1", "Аналитик (Москва)", "u1", "applied", "письмо")
    # …и единственный оставшийся кандидат — её же клон в другом городе.
    _enriched(store, "2", "Аналитик (Питер)", "Банк")

    hunter = _hunter(store)
    result = asyncio.run(hunter.apply_from_queue())
    assert result is None, "все кандидаты заблокированы на сегодня — фаза должна завершиться"


def test_productive_pass_returns_count_not_none(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Аналитик", "Банк")
    hunter = _hunter(store)

    async def fake_handle_one(listing):
        return True

    hunter._handle_one = fake_handle_one
    result = asyncio.run(hunter.apply_from_queue())
    assert result == 1, "обработали кандидата — не None"
