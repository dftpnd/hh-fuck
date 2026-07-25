"""Стоп-слова по заголовку в ранжировании откликов.

Эмбеддинг не отличает «Junior Full Stack» (0.617) и «QA Engineer fullstack»
(0.628) от нормальных ролей — лексика слишком близка к резюме, порог их не
режет. Фильтр по заголовку точен: сеньорская вакансия с «менторить джунов»
в теле не страдает.
"""
import numpy as np
from types import SimpleNamespace

from autopilot import embed
from autopilot.store import Store
from autopilot.tasks.listings import ListingHunter


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def _hunter(store, stop):
    flt = SimpleNamespace(
        daily_limit=200, max_per_run=42, exclude_title_keywords=stop,
    )
    return ListingHunter(
        adapter=None, brain=None, store=store, guard=None, prompts=None,
        flt=flt, reviewer=None, answerer=None, embedder=_StubEmbedder(),
        profile="p", profile_text="резюме",
    )


def _enriched(store, vid, title, body="описание вакансии"):
    store.enqueue("p", "Rust", vid, title, f"u{vid}", body, _vec())
    store.enrich_row("p", vid, body, "2026-07-01", _vec())


def test_title_stopwords_drop_from_ranking(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Senior Fullstack Developer")
    _enriched(store, "2", "Junior Full Stack Developer")
    _enriched(store, "3", "QA Engineer fullstack (Backend) Senior")
    _enriched(store, "4", "Инженер-Тестировщик FullStack")
    ranked = _hunter(store, ["junior", "qa", "тестировщик"])._rank_candidates()
    assert [r[1] for r in ranked] == ["1"]


def test_stopwords_check_title_not_body(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Senior Fullstack", body="будете менторить junior-разработчиков")
    ranked = _hunter(store, ["junior"])._rank_candidates()
    assert [r[1] for r in ranked] == ["1"]


def test_no_stopwords_means_no_filter(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Junior Full Stack Developer")
    ranked = _hunter(store, [])._rank_candidates()
    assert [r[1] for r in ranked] == ["1"]
