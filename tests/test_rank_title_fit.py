"""Порог по баллу заголовка в ранжировании откликов.

Отсев fail-closed: вакансия без вердикта (title_fit IS NULL) в отклик НЕ идёт —
ровно как необогащённая. Иначе падение LLM молча возвращает старое поведение,
из-за которого фулстак откликался на «Senior Go разработчик».

title_min_fit=0 — фильтр выключен (профили, которым ещё не написали target_role).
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


def _hunter(store, min_fit):
    flt = SimpleNamespace(
        daily_limit=200, max_per_run=42,
        title_min_fit=min_fit,
    )
    return ListingHunter(
        adapter=None, store=store, guard=None,
        flt=flt, letter="письмо", contacts="контакты", answerer=None, embedder=_StubEmbedder(),
        profile="p", profile_text="резюме",
    )


def _enriched(store, vid, title, fit=None):
    store.enqueue("p", "Rust", vid, title, f"u{vid}", "описание", _vec())
    store.enrich_row("p", vid, "описание", "2026-07-01", _vec())
    if fit is not None:
        store.set_title_fit("p", vid, fit, "почему-то")


def test_below_threshold_dropped(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Senior Fullstack Developer", fit=8)
    _enriched(store, "2", "Senior Go разработчик", fit=3)
    assert [r[1] for r in _hunter(store, 6)._rank_candidates()] == ["1"]


def test_threshold_is_inclusive(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Ровно по порогу", fit=6)
    assert [r[1] for r in _hunter(store, 6)._rank_candidates()] == ["1"]


def test_unjudged_never_applied(tmp_path):
    """NULL — «не судили»: fail-closed, как необогащённая вакансия."""
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Вердикта нет", fit=None)
    _enriched(store, "2", "Вердикт есть", fit=9)
    assert [r[1] for r in _hunter(store, 6)._rank_candidates()] == ["2"]


def test_zero_threshold_disables_filter(tmp_path):
    """Фильтр выключен — пропускаем и низкий балл, и отсутствие вердикта."""
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Низкий балл", fit=1)
    _enriched(store, "2", "Без вердикта", fit=None)
    assert {r[1] for r in _hunter(store, 0)._rank_candidates()} == {"1", "2"}


def test_zero_fit_dropped_not_treated_as_missing(tmp_path):
    """fit=0 — это вердикт «совсем мимо», а не отсутствие вердикта."""
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Системный аналитик", fit=0)
    assert _hunter(store, 1)._rank_candidates() == []
