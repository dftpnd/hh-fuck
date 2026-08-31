"""Судейство заголовков идёт по шортлисту и отдельно от обогащения.

Почему не в enrich_pool: у необогащённой вакансии вектор считан от карточки
выдачи, поэтому её место в шортлисте ещё неизвестно — судить рано. Сначала пул
обогащается целиком, потом судятся те, кто реально может дойти до отклика.

Почему по шортлисту: 18.08 у фулстака обогащённых без вердикта было 282, а
кандидатов на отклик — 11. Судить весь пул значит купить 96% вердиктов впустую.
"""
import asyncio

import numpy as np

from autopilot import embed
from autopilot.store import Store
from autopilot.tasks.enrich import PoolEnricher
from autopilot.tasks.shortlist import Shortlist


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


class _Flt:
    enrich_max_per_run = 10
    enrich_pace_min_seconds = 0.0
    enrich_pace_max_seconds = 0.0


class _FakeFetcher:
    def __init__(self, by_url=None):
        self._by_url = by_url or {}

    async def fetch_vacancy(self, url_or_vid):
        return self._by_url.get(url_or_vid, ("", "", ""))


class _Judge:
    """Балл по словарю заголовков; None — «модель не ответила»."""

    def __init__(self, by_title):
        self._by_title = by_title
        self.seen: list[tuple[str, str]] = []

    def score(self, title, employer=""):
        self.seen.append((title, employer))
        fit = self._by_title.get(title)
        return None if fit is None else (fit, "потому что")


BODY = "полное описание вакансии обязанности требования условия команда " * 3


def _vec(x=1.0, y=0.0):
    return embed.to_blob(np.array([x, y], dtype=np.float32))


def _enriched(store, vid, title, employer="Acme", vec=None):
    store.enqueue("p", "Rust", vid, title, f"http://hh/{vid}", "card", vec or _vec())
    store.enrich_row("p", vid, BODY, "2026-07-01", vec or _vec(), employer)


def _enricher(store, judge=None, min_sim=0.0, fetcher=None):
    short = Shortlist(store, _StubEmbedder(), "p", "резюме", min_similarity=min_sim)
    return PoolEnricher(
        store, _StubEmbedder(), _Flt(), "p",
        fetcher=fetcher or _FakeFetcher(), judge=judge, shortlist=short,
    )


def _fits(store, profile="p"):
    return {r[0]: r[1] for r in store.title_fits(profile)}


def test_judges_shortlist(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Senior Fullstack")
    judge = _Judge({"Senior Fullstack": 8})

    assert asyncio.run(_enricher(store, judge).judge_titles()) == 1

    assert _fits(store) == {"1": 8}
    assert judge.seen == [("Senior Fullstack", "Acme")]


def test_skips_vacancies_outside_shortlist(tmp_path):
    """Ниже порога косинуса — до отклика не дойдёт, значит и судить незачем."""
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Близкая", vec=_vec(1.0, 0.0))
    _enriched(store, "2", "Далёкая", vec=_vec(0.0, 1.0))
    judge = _Judge({"Близкая": 8, "Далёкая": 8})

    assert asyncio.run(_enricher(store, judge, min_sim=0.35).judge_titles()) == 1

    assert judge.seen == [("Близкая", "Acme")]
    assert _fits(store) == {"1": 8}


def test_skips_unenriched(tmp_path):
    """У необогащённой вектор от карточки — её место в шортлисте ещё неизвестно."""
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Необогащённая", "http://hh/1", "card", _vec())
    judge = _Judge({"Необогащённая": 8})

    assert asyncio.run(_enricher(store, judge).judge_titles()) == 0
    assert judge.seen == []


def test_skips_already_judged(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Уже осуждённая")
    store.set_title_fit("p", "1", 7, "раньше")
    judge = _Judge({})

    assert asyncio.run(_enricher(store, judge).judge_titles()) == 0
    assert judge.seen == []
    assert _fits(store) == {"1": 7}


def test_llm_silence_leaves_verdict_null(tmp_path):
    """Модель не ответила — строка остаётся неосуждённой и вернётся следующим проходом."""
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Senior Fullstack")

    assert asyncio.run(_enricher(store, _Judge({})).judge_titles()) == 0
    assert _fits(store) == {}
    assert store.unjudged_count("p") == 1


def test_cap_limits_one_pass(tmp_path):
    store = Store(tmp_path / "t.db")
    for vid in ("1", "2", "3"):
        _enriched(store, vid, f"Вакансия {vid}")
    judge = _Judge({f"Вакансия {v}": 8 for v in ("1", "2", "3")})

    assert asyncio.run(_enricher(store, judge).judge_titles(max_items=2)) == 2
    assert len(judge.seen) == 2


def test_without_judge_is_noop(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Senior Fullstack")

    assert asyncio.run(_enricher(store).judge_titles()) == 0
    assert _fits(store) == {}


def test_enrich_does_not_judge(tmp_path):
    """Обогащение только обогащает: судить до пересчёта вектора нечего."""
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Senior Fullstack", "http://hh/1", "card", _vec())
    judge = _Judge({"Senior Fullstack": 8})
    enricher = _enricher(
        store, judge, fetcher=_FakeFetcher({"http://hh/1": (BODY, "2026-07-01", "Acme")}),
    )

    assert asyncio.run(enricher.enrich_pool()) == 1

    assert judge.seen == []
    assert _fits(store) == {}


def test_rejudge_clears_verdicts_for_profile_only(tmp_path):
    """Правка target_role обесценивает старые баллы — сбрасываем и судим заново."""
    store = Store(tmp_path / "t.db")
    for profile in ("p", "q"):
        store.enqueue(profile, "Rust", "1", "Senior Fullstack", "http://hh/1", "card", _vec())
        store.enrich_row(profile, "1", BODY, "2026-07-01", _vec())
        store.set_title_fit(profile, "1", 8, "старый вердикт")

    assert store.clear_title_fits("p") == 1

    assert _fits(store, "p") == {}
    assert _fits(store, "q") == {"1": 8}
