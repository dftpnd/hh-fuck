"""Правило «на необогащённые вакансии не откликаемся».

Причина: у необогащённой вакансии вектор посчитан от карточки выдачи, а не
полного описания — подбор под резюме врёт, и бот откликался на весь пул
подряд. Необогащённые исключаются из ранжирования с предупреждением в лог
(лечится проходом enrich).
"""
import numpy as np

from autopilot import embed
from autopilot.store import Store
from autopilot.tasks.listings import ListingHunter


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _hunter(store):
    return ListingHunter(
        adapter=None, brain=None, store=store, guard=None, prompts=None,
        flt=None, reviewer=None, answerer=None, embedder=_StubEmbedder(),
        profile="p", profile_text="резюме",
    )


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def test_unenriched_excluded_from_ranking(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Сырая (только скан)", "u1", "rust", _vec())
    store.enqueue("p", "Rust", "2", "Обогащённая", "u2", "rust", _vec())
    store.enrich_row("p", "2", "полное описание rust", "2026-07-01", _vec())
    ranked = _hunter(store)._rank_candidates()
    assert [r[1] for r in ranked] == ["2"]


def test_all_unenriched_means_no_candidates(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Сырая", "u1", "rust", _vec())
    assert _hunter(store)._rank_candidates() == []
