"""Вакансия не должна возвращаться в проход бесконечно.

Живой случай: вакансия «Python-разработчик» (Ай-Теко) 25 раз за сутки уходила на
форму отклика. Страница вакансии недоступна (архив), маркеров «откликнуться» /
«уже откликались» на ней нет — проверка молча пропускала её, бот открывал форму
(а сам переход по response_url у hh создаёт отклик), полей там не было →
SubmitNotFound, который НИЧЕГО не записывает. Вакансия оставалась в пуле и
приходила снова следующим проходом. Здесь — три слоя защиты.
"""
import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from autopilot import embed
from autopilot.site.base import AlreadyApplied, Listing, ResponseUnavailable, SubmitNotFound
from autopilot.site.hh_listings import HhListingsOps
from autopilot.site.hh_selectors import Sel
from autopilot.store import Store
from autopilot.tasks.listings import ListingHunter


class _Loc:
    def __init__(self, n):
        self._n = n

    async def count(self):
        return self._n


class _Page:
    def __init__(self):
        self.polls = 0

    @property
    def url(self):
        return "https://hh.ru/applicant/vacancy_response?vacancyId=1"

    async def goto(self, url, **kwargs):
        pass

    async def wait_for_timeout(self, ms):
        self.polls += 1

    async def evaluate(self, script):
        return False

    def locator(self, sel):
        return _Loc(0)


def _listing():
    return Listing(id="1", title="Python-разработчик", body="", url="https://hh.ru/vacancy/1")


# --- слой 1: недоступная страница вакансии не доходит до формы ---

class _UnavailablePage(_Page):
    """«Вам недоступна эта вакансия»: ни кнопки отклика, ни маркера отклика,
    ни описания — только форма входа."""


def test_unavailable_vacancy_page_raises_before_form():
    page = _UnavailablePage()
    ops = HhListingsOps(page, None)
    with pytest.raises(ResponseUnavailable):
        asyncio.run(ops._check_vacancy_state(page, _listing()))


class _MarkupChangedPage(_Page):
    """Разметка hh поменялась: кнопок не видно, но описание на месте — вакансия
    живая, снимать её из пула нельзя."""

    def locator(self, sel):
        return _Loc(1 if sel == Sel.vacancy_description else 0)


def test_visible_description_is_not_unavailable():
    page = _MarkupChangedPage()
    ops = HhListingsOps(page, None)
    asyncio.run(ops._check_vacancy_state(page, _listing()))


# --- слой 2: на форме плашка «Вы откликнулись» и полей нет → already ---

class _Ops(HhListingsOps):
    async def _daily_limit_reached(self):
        return False

    async def _dump_buttons(self):
        return ""


class _RespondedFormPage(_Page):
    def locator(self, sel):
        return _Loc(1 if sel == Sel.vacancy_responded else 0)


def test_responded_banner_without_fields_is_already_applied():
    ops = _Ops(_RespondedFormPage(), None)
    with pytest.raises(AlreadyApplied):
        asyncio.run(ops.open_response(_listing()))


def test_no_banner_no_fields_stays_submit_not_found():
    ops = _Ops(_Page(), None)
    with pytest.raises(SubmitNotFound):
        asyncio.run(ops.open_response(_listing()))


# --- слой 3: счётчик безрезультатных заходов снимает вакансию из пула ---

class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def _hunter(store):
    flt = SimpleNamespace(daily_limit=200, max_per_run=42)
    return ListingHunter(
        adapter=None, store=store, guard=None,
        flt=flt, letter="письмо", contacts="контакты", answerer=None,
        embedder=_StubEmbedder(), profile="p", profile_text="резюме",
    )


def _seed(store):
    store.enqueue("p", "Rust", "1", "Первая", "u1", "rust", _vec())
    store.enrich_row("p", "1", "полное описание один", "2026-07-01", _vec())


def test_repeated_submit_not_found_drops_vacancy_from_pool(tmp_path):
    store = Store(tmp_path / "t.db")
    _seed(store)
    hunter = _hunter(store)

    async def fake_handle_one(listing):
        raise SubmitNotFound(listing.title)

    hunter._handle_one = fake_handle_one
    for _ in range(3):
        asyncio.run(hunter.apply_from_queue())

    assert store.candidates_for("p") == [], \
        "после серии безрезультатных заходов вакансия не должна возвращаться в проход"
