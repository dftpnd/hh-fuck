"""Шортлист: кто из пула вообще может дойти до отклика.

Один источник правды для двух потребителей. Ранжирование берёт отсюда кандидатов
и досортировывает, а судья заголовка судит РОВНО этот же набор — иначе бот платит
за вердикты, которые никто не спросит: у фулстака 18.08 шортлист был 11 вакансий
из 282 обогащённых, то есть 96% вердиктов ушло бы в никуда.

Порядок фильтров дешёвый→дорогой: группы (строки) до косинуса (матрица
векторов). Отсева по стоп-словам заголовка больше нет — «свой ли заголовок»
целиком решает судья. Балл судьи здесь НЕ учитывается: иначе судья не увидел бы
тех, кого ещё не судил.
"""
import numpy as np

from autopilot import embed
from autopilot.store import Store
from autopilot.tasks.shortlist import Shortlist


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _vec(x=1.0, y=0.0):
    return embed.to_blob(np.array([x, y], dtype=np.float32))


def _row(store, vid, title, group="Rust", vec=None, enriched=True):
    store.enqueue("p", group, vid, title, f"u{vid}", "описание", vec or _vec())
    if enriched:
        store.enrich_row("p", vid, "описание", "2026-07-01", vec or _vec())


def _shortlist(store, *, groups=None, min_sim=0.0):
    return Shortlist(
        store, _StubEmbedder(), "p", "резюме",
        groups=groups or [], min_similarity=min_sim,
    )


def _ids(rows):
    return [r[1][0] for r in rows]


def test_returns_score_with_row(tmp_path):
    store = Store(tmp_path / "t.db")
    _row(store, "1", "Senior Fullstack")
    (score, row), = _shortlist(store).candidates()
    assert score == 1.0
    assert row[2] == "Senior Fullstack"


def test_foreign_groups_dropped(tmp_path):
    store = Store(tmp_path / "t.db")
    _row(store, "1", "Своя", group="Frontend React")
    _row(store, "2", "Чужая", group="Системный аналитик")
    assert _ids(_shortlist(store, groups=["Frontend React"]).candidates()) == ["1"]


def test_no_groups_means_whole_pool(tmp_path):
    store = Store(tmp_path / "t.db")
    _row(store, "1", "Одна", group="A")
    _row(store, "2", "Другая", group="B")
    assert sorted(_ids(_shortlist(store).candidates())) == ["1", "2"]


def test_title_stopwords_are_gone(tmp_path):
    """Стоп-слов больше нет: «Junior Fullstack» доходит до судьи, а не режется строкой."""
    store = Store(tmp_path / "t.db")
    _row(store, "1", "Senior Fullstack")
    _row(store, "2", "Junior Fullstack")
    assert sorted(_ids(_shortlist(store).candidates())) == ["1", "2"]


def test_unenriched_dropped(tmp_path):
    """У необогащённых вектор считан от карточки — score врёт, судить рано."""
    store = Store(tmp_path / "t.db")
    _row(store, "1", "Обогащённая")
    _row(store, "2", "Необогащённая", enriched=False)
    assert _ids(_shortlist(store).candidates()) == ["1"]


def test_below_similarity_dropped(tmp_path):
    store = Store(tmp_path / "t.db")
    _row(store, "1", "Близкая", vec=_vec(1.0, 0.0))
    _row(store, "2", "Далёкая", vec=_vec(0.0, 1.0))
    assert _ids(_shortlist(store, min_sim=0.35).candidates()) == ["1"]


def test_applied_dropped(tmp_path):
    store = Store(tmp_path / "t.db")
    _row(store, "1", "Свежая")
    _row(store, "2", "Отработанная")
    store.record_application("p", "2", "Отработанная", "u2", "applied", None)
    assert _ids(_shortlist(store).candidates()) == ["1"]


def test_title_fit_is_not_filtered_here(tmp_path):
    """Судья должен видеть и неосуждённых, и отсеянных — фильтрует ранжирование."""
    store = Store(tmp_path / "t.db")
    _row(store, "1", "Без вердикта")
    _row(store, "2", "Низкий балл")
    store.set_title_fit("p", "2", 0, "мимо")
    assert sorted(_ids(_shortlist(store).candidates())) == ["1", "2"]


def test_empty_pool_is_empty(tmp_path):
    assert _shortlist(Store(tmp_path / "t.db")).candidates() == []


def test_unjudged_returns_only_rows_without_verdict(tmp_path):
    store = Store(tmp_path / "t.db")
    _row(store, "1", "Без вердикта")
    _row(store, "2", "С вердиктом")
    _row(store, "3", "Вне шортлиста", vec=_vec(0.0, 1.0))
    store.set_title_fit("p", "2", 7, "ок")
    short = _shortlist(store, min_sim=0.35)
    assert short.unjudged() == [("1", "Без вердикта", "")]


def test_unjudged_persists_shortlist_size(tmp_path):
    """Размер шортлиста без вердикта уходит в profile_meta — по нему виджет решает,

    звать ли судью. Пул целиком (unjudged_count) для этого не годится: подпороговых
    судья не видит, число не падает никогда, и виджет 27.08 ушёл в 181 холостое
    судейство подряд.
    """
    store = Store(tmp_path / "t.db")
    _row(store, "1", "В шортлисте")
    _row(store, "2", "Под порогом", vec=_vec(0.0, 1.0))
    short = _shortlist(store, min_sim=0.35)

    assert len(short.unjudged()) == 1
    assert store.get_unjudged_shortlist("p") == 1
    assert store.unjudged_count("p") == 2

    store.set_title_fit("p", "1", 7, "ок")
    assert short.unjudged() == []
    assert store.get_unjudged_shortlist("p") == 0
