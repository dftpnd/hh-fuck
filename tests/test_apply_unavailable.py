import asyncio

import pytest

from autopilot.site.base import Listing, ResponseUnavailable
from autopilot.site.hh_listings import HhListingsOps

FORCE_QUICK_URL = "https://hh.ru/vacancy/1?forceQuickResponse=true"


class _FakePage:
    def __init__(self, url):
        self._url = url
        self.gotos = []

    @property
    def url(self):
        return self._url

    async def goto(self, url, **kwargs):
        self.gotos.append(url)

    async def wait_for_timeout(self, ms):
        return None


def _listing():
    return Listing(id="1", title="LLM разработчик", body="", url="https://hh.ru/vacancy/1")


def test_respond_raises_on_force_quick_response():
    page = _FakePage(FORCE_QUICK_URL)
    ops = HhListingsOps(page, None)
    with pytest.raises(ResponseUnavailable):
        asyncio.run(ops.respond_to_listing(_listing(), "письмо", lambda q, o: ""))
    assert page.gotos == [
        "https://hh.ru/applicant/vacancy_response?vacancyId=1"
    ], "должны только открыть форму, без reload"
