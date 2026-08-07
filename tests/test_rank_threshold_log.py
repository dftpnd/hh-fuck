"""Отсев по min_similarity должен быть виден в логе.

Три соседних фильтра в _rank_candidates (группы, стоп-слова заголовка,
необогащённые) о себе сообщают, а порог резал молча. Из-за этого прохода
07.08.26 в логе выглядел так, будто в пуле честно был один кандидат:
между «Стоп-слова заголовка: 179» и «топ 1 из 1» бесследно исчезали 364
вакансии, а итог «Все кандидаты пула отработаны» читался как «вакансии
кончились» вместо «порог выше потолка шкалы».
"""
import numpy as np
from types import SimpleNamespace

from loguru import logger

from autopilot import embed
from autopilot.store import Store
from autopilot.tasks.listings import ListingHunter


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _blob(x, y):
    return embed.to_blob(np.array([x, y], dtype=np.float32))


def _hunter(store, min_similarity):
    flt = SimpleNamespace(
        daily_limit=200, max_per_run=42, exclude_title_keywords=[],
    )
    return ListingHunter(
        adapter=None, brain=None, store=store, guard=None, prompts=None,
        flt=flt, reviewer=None, answerer=None, embedder=_StubEmbedder(),
        profile="p", profile_text="резюме", min_similarity=min_similarity,
    )


def _enriched(store, vid, title, vec):
    store.enqueue("p", "Rust", vid, title, f"u{vid}", "описание", vec)
    store.enrich_row("p", vid, "описание", "2026-07-01", vec)


def _rank_logged(hunter):
    lines = []
    sink = logger.add(lines.append, level="INFO", format="{message}")
    try:
        ranked = hunter._rank_candidates()
    finally:
        logger.remove(sink)
    return ranked, "".join(lines)


def test_threshold_cut_is_logged_with_counts_and_best_score(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Подходящая", _blob(1.0, 0.0))
    _enriched(store, "2", "Ниже порога", _blob(0.1, 1.0))
    _enriched(store, "3", "Тоже ниже", _blob(0.0, 1.0))

    ranked, log = _rank_logged(_hunter(store, 0.5))

    assert [r[1] for r in ranked] == ["1"]
    assert "Ниже порога 0.50" in log
    assert "2 из 3" in log
    # Лучший score в логе — до отсева: по нему видно, что порог выше потолка шкалы.
    assert "1.000" in log


def test_threshold_cut_of_everything_is_logged(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Единственная", _blob(1.0, 0.0))

    ranked, log = _rank_logged(_hunter(store, 1.5))

    assert ranked == []
    assert "Ниже порога 1.50" in log
    assert "1 из 1" in log


def test_no_threshold_no_line(tmp_path):
    store = Store(tmp_path / "t.db")
    _enriched(store, "1", "Единственная", _blob(1.0, 0.0))

    ranked, log = _rank_logged(_hunter(store, 0.0))

    assert [r[1] for r in ranked] == ["1"]
    assert "Ниже порога" not in log
