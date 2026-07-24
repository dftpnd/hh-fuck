import asyncio

import pytest

from autopilot.site import hh_captcha
from autopilot.site.base import CaptchaUnsolved, Listing
from autopilot.site.hh_listings import HhListingsOps

RESPONSE_URL = "https://hh.ru/applicant/vacancy_response?vacancyId=1"
CAPTCHA_URL = (
    "https://hh.ru/account/captcha?backurl=https%3A%2F%2Fhh.ru%2Fvacancy%2F1"
    "%3FforceQuickResponse%3Dtrue&state=abc"
)


class _ReachedDailyLimit(Exception):
    pass


class _FakePage:
    def __init__(self, urls):
        self._urls = urls
        self._i = 0
        self.gotos = []

    @property
    def url(self):
        return self._urls[min(self._i, len(self._urls) - 1)]

    async def goto(self, url, **kwargs):
        self.gotos.append(url)

    async def wait_for_timeout(self, ms):
        self._i += 1

    async def wait_for_load_state(self, *a, **k):
        return None


class _OpsStoppedAfterCaptcha(HhListingsOps):
    """Дальше капчи не идём: следующий шаг отклика подменён маркером."""

    async def _daily_limit_reached(self) -> bool:
        raise _ReachedDailyLimit


async def _record(sink):
    sink.append(1)


def _listing():
    return Listing(id="1", title="LLM разработчик", body="", url="https://hh.ru/vacancy/1")


def test_apply_pings_and_waits_out_captcha(monkeypatch):
    monkeypatch.setattr(hh_captcha, "POLL_SECONDS", 0.001)
    monkeypatch.setattr(hh_captcha, "MAX_WAIT_SECONDS", 10.0)
    page = _FakePage([CAPTCHA_URL, CAPTCHA_URL, RESPONSE_URL])
    pinged = []
    ops = _OpsStoppedAfterCaptcha(page, None, on_captcha=lambda: _record(pinged))

    with pytest.raises(_ReachedDailyLimit):
        asyncio.run(ops.respond_to_listing(_listing(), "письмо", lambda q, o: ""))

    assert pinged == [1], "капча в откликах должна пинговать в TG"


def test_apply_raises_when_captcha_unsolved(monkeypatch):
    monkeypatch.setattr(hh_captcha, "POLL_SECONDS", 1.0)
    monkeypatch.setattr(hh_captcha, "MAX_WAIT_SECONDS", 2.0)
    page = _FakePage([CAPTCHA_URL])
    ops = _OpsStoppedAfterCaptcha(page, None)

    with pytest.raises(CaptchaUnsolved):
        asyncio.run(ops.respond_to_listing(_listing(), "письмо", lambda q, o: ""))
