import asyncio

import numpy as np

from autopilot import embed
from autopilot.site.hh_fetch import VacancyUnavailable
from autopilot.store import Store
from autopilot.tasks.enrich import PoolEnricher


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


class _Flt:
    enrich_max_per_run = 10
    enrich_pace_min_seconds = 0.0
    enrich_pace_max_seconds = 0.0


class _FakeFetcher:
    def __init__(self, by_url):
        self._by_url = by_url
        self.seen: list[str] = []

    async def fetch_vacancy(self, url_or_vid):
        self.seen.append(url_or_vid)
        val = self._by_url.get(url_or_vid, ("", "", ""))
        if isinstance(val, Exception):
            raise val
        return val


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def test_enrich_uses_injected_fetcher_and_skips_empty(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Полная", "http://hh/1", "card", _vec())
    store.enqueue("p", "Rust", "2", "Пустая", "http://hh/2", "card", _vec())
    fetcher = _FakeFetcher(
        {"http://hh/1": ("полное описание вакансии rust разработчик обязанности требования условия " * 3, "2026-07-01", "Acme")}
    )

    enricher = PoolEnricher(store, _StubEmbedder(), _Flt(), "p", fetcher=fetcher)
    done = asyncio.run(enricher.enrich_pool())

    assert done == 1
    assert store.unenriched_count("p") == 1
    assert fetcher.seen == ["http://hh/1", "http://hh/2"]


def test_enrich_marks_unavailable_and_drops_from_queue(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Живая", "http://hh/1", "card", _vec())
    store.enqueue("p", "Rust", "2", "Мёртвая", "http://hh/2", "card", _vec())
    fetcher = _FakeFetcher(
        {
            "http://hh/1": ("полное описание вакансии rust разработчик обязанности требования условия " * 3, "2026-07-01", "Acme"),
            "http://hh/2": VacancyUnavailable("2"),
        }
    )

    enricher = PoolEnricher(store, _StubEmbedder(), _Flt(), "p", fetcher=fetcher)
    done = asyncio.run(enricher.enrich_pool())

    assert done == 1
    assert store.unenriched_count("p") == 0


def test_enrich_treats_short_body_as_failure(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Мусор", "http://hh/1", "card", _vec())
    fetcher = _FakeFetcher({"http://hh/1": ("HR Brand award winner", "", "")})

    enricher = PoolEnricher(store, _StubEmbedder(), _Flt(), "p", fetcher=fetcher)
    done = asyncio.run(enricher.enrich_pool())

    assert done == 0
    assert store.unenriched_count("p") == 1
