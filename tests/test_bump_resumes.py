"""Подъём резюме в поиске на старте фазы откликов.

hh показывает кнопку раз в 4 часа: пока таймер идёт, её на странице нет — это
норма, фаза откликов от этого падать не должна.
"""
import asyncio

from autopilot.site.hh_listings import HhListingsOps
from autopilot.site.hh_selectors import Sel


class _Btn:
    def __init__(self, page):
        self._page = page

    async def click(self, timeout=None):
        self._page.clicks += 1


class _Loc:
    def __init__(self, page, buttons):
        self._page = page
        self._buttons = buttons

    @property
    def first(self):
        return self

    async def wait_for(self, state=None, timeout=None):
        if not self._buttons:
            from playwright.async_api import TimeoutError as PWTimeout
            raise PWTimeout("нет кнопки")

    async def all(self):
        return self._buttons


class _Page:
    def __init__(self, buttons):
        self.visited = []
        self.clicks = 0
        self._n = buttons

    async def goto(self, url, **kwargs):
        self.visited.append(url)

    async def wait_for_timeout(self, ms):
        pass

    def locator(self, sel):
        if sel == Sel.resume_update_button:
            return _Loc(self, [_Btn(self) for _ in range(self._n)])
        return _Loc(self, [])


def test_bumps_every_resume_on_profile_page():
    page = _Page(buttons=2)
    bumped = asyncio.run(HhListingsOps(page, None).bump_resumes())
    assert page.visited == [Sel.profile_url]
    assert (bumped, page.clicks) == (2, 2)


def test_no_button_is_not_an_error():
    page = _Page(buttons=0)
    assert asyncio.run(HhListingsOps(page, None).bump_resumes()) == 0
    assert page.clicks == 0
