import asyncio

from autopilot.site.webform import fill_web_form, is_google_form
from autopilot.site.webform.snapshot import COLLECT_JS


def test_google_hosts_route_to_gform():
    assert is_google_form("https://forms.gle/abc123")
    assert is_google_form("https://docs.google.com/forms/d/e/xyz/viewform")


def test_other_hosts_are_not_google():
    assert not is_google_form("https://global-generations.com/careers/jobs/fullstack")
    assert not is_google_form("https://forms.yandex.ru/u/123/")
    assert not is_google_form("")


class FakeGuardedPage:
    def __init__(self, url: str):
        self.url = url
        self.init_scripted = False
        self.routed = False

    async def add_init_script(self, script):
        self.init_scripted = True

    async def route(self, pattern, handler):
        self.routed = True

    async def bring_to_front(self):
        pass

    async def goto(self, url, **kw):
        pass

    async def wait_for_timeout(self, ms):
        pass

    async def evaluate(self, script, *args):
        if script == COLLECT_JS:
            return []
        return ""

    async def screenshot(self, **kw):
        pass

    async def close(self):
        pass


class FakeContext:
    def __init__(self, page):
        self._page = page

    async def new_page(self):
        return self._page


def test_fill_web_form_installs_guard_when_dry_run():
    page = FakeGuardedPage("https://jobs.example.com/apply")
    context = FakeContext(page)
    result = asyncio.run(
        fill_web_form(context, "https://jobs.example.com/apply", lambda *a: "",
                      submit=False, brain=object())
    )
    assert page.init_scripted
    assert page.routed
    assert result["status"] == "stuck"


def test_fill_web_form_installs_no_guard_when_submit():
    page = FakeGuardedPage("https://jobs.example.com/apply")
    context = FakeContext(page)
    result = asyncio.run(
        fill_web_form(context, "https://jobs.example.com/apply", lambda *a: "",
                      submit=True, brain=object())
    )
    assert not page.init_scripted
    assert not page.routed
    assert result["status"] == "stuck"
