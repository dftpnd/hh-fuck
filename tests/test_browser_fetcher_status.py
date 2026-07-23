import asyncio

import pytest

from autopilot.site import hh_fetch
from autopilot.site.hh_fetch import BrowserFetcher, VacancyUnavailable

VACANCY_URL = "https://hh.ru/vacancy/1"
CAPTCHA_URL = "https://hh.ru/account/captcha?backurl=https%3A%2F%2Fhh.ru%2Fvacancy%2F1"


class _FakeResponse:
    def __init__(self, status):
        self.status = status


class _FakePage:
    def __init__(self, status, urls, contents):
        self._status = status
        self._urls = urls if isinstance(urls, list) else [urls]
        self._contents = contents if isinstance(contents, list) else [contents]
        self._i = 0
        self.closed = False

    @property
    def url(self):
        return self._urls[min(self._i, len(self._urls) - 1)]

    async def goto(self, url, **kwargs):
        return _FakeResponse(self._status)

    async def wait_for_timeout(self, ms):
        if ms and ms > 0:
            self._i += 1

    async def wait_for_load_state(self, *a, **k):
        return None

    async def content(self):
        return self._contents[min(self._i, len(self._contents) - 1)]

    async def close(self):
        self.closed = True


class _FakeContext:
    def __init__(self, page):
        self._page = page

    async def new_page(self):
        return self._page


def _live_html():
    body = "полное описание вакансии обязанности требования условия работы " * 5
    return (
        '<template id="HH-Lux-InitialState">'
        + '{"vacancyView":{"description":"' + body + '",'
        '"publicationDate":"2026-07-01T10:00:00+0300",'
        '"company":{"visibleName":"Acme"}}}'
        + "</template>"
    )


@pytest.mark.parametrize("status", [403, 404])
def test_browser_fetcher_marks_dead_status_unavailable(status):
    page = _FakePage(status, VACANCY_URL, "<html></html>")
    fetcher = BrowserFetcher(_FakeContext(page), read_pause_ms=(0, 0))

    with pytest.raises(VacancyUnavailable):
        asyncio.run(fetcher.fetch_vacancy("1"))
    assert page.closed


def test_browser_fetcher_parses_live_page():
    page = _FakePage(200, VACANCY_URL, _live_html())
    fetcher = BrowserFetcher(_FakeContext(page), read_pause_ms=(0, 0))

    body, published, employer = asyncio.run(fetcher.fetch_vacancy("1"))

    assert len(body) >= 100
    assert published == "2026-07-01"
    assert employer == "Acme"
    assert page.closed


def test_browser_fetcher_waits_out_captcha_then_parses(monkeypatch):
    monkeypatch.setattr(hh_fetch, "CAPTCHA_POLL_SECONDS", 0.001)
    monkeypatch.setattr(hh_fetch, "CAPTCHA_MAX_WAIT_SECONDS", 10.0)
    page = _FakePage(200, [CAPTCHA_URL, CAPTCHA_URL, VACANCY_URL], _live_html())
    pinged = []
    fetcher = BrowserFetcher(
        _FakeContext(page),
        read_pause_ms=(0, 0),
        on_captcha=lambda: _record(pinged),
    )

    body, published, employer = asyncio.run(fetcher.fetch_vacancy("1"))

    assert len(body) >= 100
    assert employer == "Acme"
    assert pinged == [1]
    assert page.closed


def test_browser_fetcher_gives_up_when_captcha_unsolved(monkeypatch):
    monkeypatch.setattr(hh_fetch, "CAPTCHA_POLL_SECONDS", 1.0)
    monkeypatch.setattr(hh_fetch, "CAPTCHA_MAX_WAIT_SECONDS", 2.0)
    page = _FakePage(200, CAPTCHA_URL, "<html><body>captcha</body></html>")
    fetcher = BrowserFetcher(_FakeContext(page), read_pause_ms=(0, 0))

    body, published, employer = asyncio.run(fetcher.fetch_vacancy("1"))

    assert body == ""
    assert page.closed


async def _record(sink):
    sink.append(1)
