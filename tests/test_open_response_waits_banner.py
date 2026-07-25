"""Гонка детекта «уже откликались» с клиентским рендером hh.

Плашка «Вы откликнулись»/«Вас пригласили» рисуется JS позже domcontentloaded:
мгновенная проверка её пропускала, бот заполнял письмо (hh сохранял черновик),
а отправку останавливал только SubmitNotFound. open_response обязан ЖДАТЬ,
пока появится либо плашка (→ AlreadyApplied), либо сама форма отклика.
"""
import asyncio

import pytest

from autopilot.site.base import AlreadyApplied, Listing
from autopilot.site.hh_listings import HhListingsOps

RESPONSE_URL = "https://hh.ru/applicant/vacancy_response?vacancyId=1"


class _Loc:
    def __init__(self, n):
        self._n = n

    async def count(self):
        return self._n


class _LateBannerPage:
    def __init__(self):
        self.polls = 0

    @property
    def url(self):
        return RESPONSE_URL

    async def goto(self, url, **kwargs):
        pass

    async def wait_for_timeout(self, ms):
        pass

    async def evaluate(self, script):
        return False

    def locator(self, sel):
        return _Loc(0)


class _OpsLateBanner(HhListingsOps):
    async def _daily_limit_reached(self):
        return False

    async def _page_says_responded(self):
        self._page.polls += 1
        return self._page.polls >= 3


def _listing():
    return Listing(id="1", title="Go dev", body="", url="https://hh.ru/vacancy/1")


def test_banner_rendered_late_still_detected():
    page = _LateBannerPage()
    ops = _OpsLateBanner(page, None)
    with pytest.raises(AlreadyApplied):
        asyncio.run(ops.open_response(_listing()))
    assert page.polls >= 3, "детект должен опрашивать плашку, а не проверять один раз"


class _ChatButtonPage(_LateBannerPage):
    def locator(self, sel):
        return _Loc(1 if "open-vacancy-chat" in sel else 0)


class _OpsNoBanner(HhListingsOps):
    async def _daily_limit_reached(self):
        return False

    async def _page_says_responded(self):
        return False

    async def _dump_buttons(self):
        return ""


def test_chat_button_means_already_applied():
    """Кнопка «Чат» по отклику — DOM-признак диалога: отклик точно был, даже если
    текст плашки неизвестен. Детект мгновенный, без ожидания всех 5 секунд."""
    page = _ChatButtonPage()
    ops = _OpsNoBanner(page, None)
    with pytest.raises(AlreadyApplied):
        asyncio.run(ops.open_response(_listing()))
    assert page.polls <= 1, "кнопка чата видна сразу — не ждать весь таймаут"


class _ClickableLoc(_Loc):
    def __init__(self, n, page, sel):
        super().__init__(n)
        self._pg, self._sel = page, sel

    @property
    def first(self):
        return self

    async def click(self, **kwargs):
        self._pg.clicked.append(self._sel)


class _RelocationPage(_LateBannerPage):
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
    ops = _OpsNoBanner(page, None)
    asyncio.run(ops.open_response(_listing()))
    assert any("relocation-warning-confirm" in c for c in page.clicked), \
        "модалку «в другой стране» надо подтверждать"


def test_nothing_appears_soft_skip():
    """Ни плашки, ни формы за весь таймаут — не тратим LLM и не заполняем вслепую:
    мягкий пропуск (SubmitNotFound), вакансия остаётся в пуле."""
    from autopilot.site.base import SubmitNotFound

    page = _LateBannerPage()
    ops = _OpsNoBanner(page, None)
    with pytest.raises(SubmitNotFound):
        asyncio.run(ops.open_response(_listing()))
