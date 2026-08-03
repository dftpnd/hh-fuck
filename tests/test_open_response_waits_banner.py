"""Детект «уже откликались» — на СТРАНИЦЕ ВАКАНСИИ, до формы отклика.

Открытие формы (vacancy_response?vacancyId=…) у hh само создаёт отклик без
письма, поэтому проверять там уже поздно: раньше каждая такая вакансия уходила
работодателю пустым откликом, а мы записывали её как «уже откликались».
Маркеры на вакансии рисует JS с задержкой — детект обязан ждать их появления.
"""
import asyncio

import pytest

from autopilot.site.base import AlreadyApplied, LikelyRejection, Listing, SubmitNotFound
from autopilot.site.hh_listings import HhListingsOps
from autopilot.site.hh_selectors import Sel

RESPONSE_URL = "https://hh.ru/applicant/vacancy_response?vacancyId=1"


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
        return RESPONSE_URL

    async def goto(self, url, **kwargs):
        pass

    async def wait_for_timeout(self, ms):
        self.polls += 1

    async def evaluate(self, script):
        return False

    def locator(self, sel):
        return _Loc(0)


def _listing():
    return Listing(id="1", title="Go dev", body="", url="https://hh.ru/vacancy/1")


class _LateRespondedPage(_Page):
    """Маркер отклика («Чат») появляется только на третьем опросе."""

    def locator(self, sel):
        if sel == Sel.vacancy_responded:
            return _Loc(1 if self.polls >= 2 else 0)
        return _Loc(0)


def test_responded_marker_rendered_late_still_detected():
    page = _LateRespondedPage()
    ops = HhListingsOps(page, None)
    with pytest.raises(AlreadyApplied):
        asyncio.run(ops._check_vacancy_state(page, _listing()))
    assert page.polls >= 2, "маркер надо опрашивать, а не проверять один раз"


class _AppliablePage(_Page):
    """Свежая вакансия: видна кнопка «Откликнуться», отклика ещё нет."""

    def locator(self, sel):
        return _Loc(1 if sel == Sel.vacancy_apply_button else 0)


def test_apply_button_means_not_applied_yet():
    page = _AppliablePage()
    ops = HhListingsOps(page, None)
    asyncio.run(ops._check_vacancy_state(page, _listing()))
    assert page.polls == 0, "кнопка отклика видна сразу — не ждать весь таймаут"


class _RejectionPage(_AppliablePage):
    async def evaluate(self, script):
        return "отказ" in script


def test_rejection_forecast_stops_before_form():
    page = _RejectionPage()
    ops = HhListingsOps(page, None)
    with pytest.raises(LikelyRejection):
        asyncio.run(ops._check_vacancy_state(page, _listing()))


class _Ops(HhListingsOps):
    async def _daily_limit_reached(self):
        return False

    async def _dump_buttons(self):
        return ""


class _ClickableLoc(_Loc):
    def __init__(self, n, page, sel):
        super().__init__(n)
        self._pg, self._sel = page, sel

    @property
    def first(self):
        return self

    async def click(self, **kwargs):
        self._pg.clicked.append(self._sel)


class _RelocationPage(_Page):
    """Модалка «вакансия в другой стране»: подтверждение открывает форму."""

    def __init__(self):
        super().__init__()
        self.clicked = []

    def locator(self, sel):
        confirmed = any("relocation-warning-confirm" in c for c in self.clicked)
        if "relocation-warning-confirm" in sel and not confirmed:
            return _ClickableLoc(1, self, sel)
        if "vacancy-response-submit-popup" in sel and confirmed:
            return _Loc(1)
        return _ClickableLoc(0, self, sel)


def test_relocation_warning_confirmed_and_form_opens():
    page = _RelocationPage()
    ops = _Ops(page, None)
    asyncio.run(ops.open_response(_listing()))
    assert any("relocation-warning-confirm" in c for c in page.clicked), \
        "модалку «в другой стране» надо подтверждать"


def test_nothing_appears_soft_skip():
    """Полей формы нет за весь таймаут — приложить письмо некуда: мягкий пропуск
    (SubmitNotFound), вакансия остаётся в пуле."""
    page = _Page()
    ops = _Ops(page, None)
    with pytest.raises(SubmitNotFound):
        asyncio.run(ops.open_response(_listing()))
