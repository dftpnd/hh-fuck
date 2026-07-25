"""Правило «профиль откликается только на вакансии своих групп поиска».

Причина: в пуле профиля могут остаться строки чужих/переименованных групп
(старые сканы до пер-профильного пула). Ранжирование должно брать только
группы текущего конфига профиля — иначе фулстак откликается на аналитика.
"""
import numpy as np

from autopilot import embed
from autopilot.store import Store
from autopilot.tasks.listings import ListingHunter


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _hunter(store, groups):
    return ListingHunter(
        adapter=None, brain=None, store=store, guard=None, prompts=None,
        flt=None, reviewer=None, answerer=None, embedder=_StubEmbedder(),
        profile="p", profile_text="резюме", groups=groups,
    )


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def _enriched(store, group, vid, title):
    store.enqueue("p", group, vid, title, f"u{vid}", "тело", _vec())
    store.enrich_row("p", vid, "полное описание вакансии", "2026-07-01", _vec())


def test_foreign_group_excluded_from_ranking(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "Fullstack Node.js", "1", "Fullstack-разработчик")
    _enriched(store, "Системный аналитик", "2", "Системный аналитик")
    ranked = _hunter(store, ["Fullstack Node.js"])._rank_candidates()
    assert [r[1] for r in ranked] == ["1"]


def test_empty_groups_means_whole_pool(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "Fullstack Node.js", "1", "Fullstack-разработчик")
    _enriched(store, "Системный аналитик", "2", "Системный аналитик")
    ranked = _hunter(store, [])._rank_candidates()
    assert {r[1] for r in ranked} == {"1", "2"}
