import asyncio

from autopilot.site.webform import (
    collect_frames,
    fill_web_form,
    is_google_form,
    is_hh_url,
)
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


# --- на hh агента не пускаем: контекст залогинен под пользователем ---

def test_hh_urls_are_recognized():
    assert is_hh_url("https://hh.ru/vacancy/123")
    assert is_hh_url("https://spb.hh.ru/employer/45")
    assert is_hh_url("HTTPS://HH.RU/chat/1")


def test_lookalike_hosts_are_not_hh():
    assert not is_hh_url("https://hh.ru.evil.com/phish")
    assert not is_hh_url("https://nothh.ru/apply")
    assert not is_hh_url("https://jobs.example.com/apply")
    assert not is_hh_url("")


def test_hh_link_is_refused_without_opening_a_page():
    class NoPages:
        async def new_page(self):
            raise AssertionError("страницу открывать нельзя")

    res = asyncio.run(
        fill_web_form(NoPages(), "https://hh.ru/vacancy/123", lambda *a: "",
                      submit=True, brain=object())
    )
    assert res["status"] == "stuck"
    assert res["filled"] == 0
    assert "hh" in res["reason"] and "вручную" in res["reason"]
    assert res["url"] == "https://hh.ru/vacancy/123"
    assert res["shot"] == ""


# --- гейт логина/капчи ОБЪЯСНЯЕТ тупик, а не предупреждает его ---

class FakeFrame:
    def __init__(self, url):
        self.url = url


class FakeLocator:
    async def fill(self, value):
        pass

    async def click(self):
        pass


class PageWithForm(FakeGuardedPage):
    """Страница с рабочей формой, но со словом «Войдите» в шапке."""

    def __init__(self, url, elements, frames=(), has_password=False):
        super().__init__(url)
        self.elements = elements
        self.frames = list(frames)
        self.has_password = has_password
        self.touched = []

    async def evaluate(self, script, *args):
        if script == COLLECT_JS:
            return self.elements
        if "password" in script:
            return self.has_password
        return ""

    def locator(self, selector):
        self.touched.append(selector)
        return FakeLocator()


class OneShotBrain:
    def __init__(self, replies):
        self.replies = list(replies)

    def complete(self, system, user, max_tokens=None):
        return self.replies.pop(0) if self.replies else '{"action":"done","ref":-1}'


def _els():
    return [
        {"ref": 0, "kind": "text", "label": "Войдите или укажите имя", "options": [],
         "required": True, "value": "", "href": "", "foreign": False},
        {"ref": 1, "kind": "button", "label": "Отправить", "options": [], "required": False,
         "value": "", "href": "", "foreign": False},
    ]


def test_login_word_on_page_no_longer_blocks_a_fillable_form():
    page = PageWithForm("https://jobs.example.com/apply", _els())
    brain = OneShotBrain(['{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                          '{"action":"done","ref":-1}'])
    res = asyncio.run(
        fill_web_form(FakeContext(page), "https://jobs.example.com/apply",
                      lambda *a: "Максим", submit=True, brain=brain)
    )
    assert res["status"] == "submitted"


def test_captcha_iframe_explains_the_dead_end():
    page = PageWithForm("https://jobs.example.com/apply", [],
                        frames=[FakeFrame("https://www.google.com/recaptcha/api2/anchor")])
    res = asyncio.run(
        fill_web_form(FakeContext(page), "https://jobs.example.com/apply",
                      lambda *a: "", submit=True, brain=OneShotBrain([]))
    )
    assert res["status"] == "stuck"
    assert "капча" in res["reason"]


def test_visible_password_field_explains_the_dead_end():
    page = PageWithForm("https://jobs.example.com/apply", [], has_password=True)
    res = asyncio.run(
        fill_web_form(FakeContext(page), "https://jobs.example.com/apply",
                      lambda *a: "", submit=True, brain=OneShotBrain([]))
    )
    assert res["status"] == "stuck"
    assert "вход" in res["reason"].lower()


def test_stuck_without_gate_keeps_agent_reason():
    page = PageWithForm("https://jobs.example.com/apply", [])
    res = asyncio.run(
        fill_web_form(FakeContext(page), "https://jobs.example.com/apply",
                      lambda *a: "", submit=True, brain=OneShotBrain([]))
    )
    assert res["status"] == "stuck"
    assert "полей" in res["reason"]


# --- анкета внутри iframe: снимок собирается со всех видимых фреймов ---

class SnapFrameElement:
    def __init__(self, box):
        self._box = box

    async def bounding_box(self):
        return self._box


class SnapFrame:
    def __init__(self, elements, box=None):
        self._elements = elements
        self._box = box

    async def evaluate(self, script, *args):
        return [dict(el) for el in self._elements]

    async def frame_element(self):
        return SnapFrameElement(self._box)


class SnapPage:
    def __init__(self, frames):
        self.frames = frames

    async def evaluate(self, script, *args):
        return []


def _snap_el(ref, kind, label):
    return {"ref": ref, "kind": kind, "label": label, "options": [], "required": False,
            "value": "", "href": "", "foreign": False}


def test_collect_frames_merges_iframe_fields_with_through_refs():
    main = SnapFrame([_snap_el(0, "text", "Промокод")])
    embed = SnapFrame([_snap_el(0, "text", "Имя"), _snap_el(1, "button", "ОТПРАВИТЬ")],
                      box={"width": 800, "height": 600})
    elements, frames = asyncio.run(collect_frames(SnapPage([main, embed])))
    assert [el["ref"] for el in elements] == [0, 1, 2]
    assert [el["local"] for el in elements] == [0, 0, 1]
    assert [el["frame"] for el in elements] == [0, 1, 1]
    assert frames == [main, embed]


def test_collect_frames_skips_invisible_frames():
    main = SnapFrame([_snap_el(0, "button", "ОТКЛИКНУТЬСЯ")])
    hidden = SnapFrame([_snap_el(0, "text", "Чат поддержки")], box={"width": 0, "height": 0})
    elements, frames = asyncio.run(collect_frames(SnapPage([main, hidden])))
    assert [el["label"] for el in elements] == ["ОТКЛИКНУТЬСЯ"]
    assert frames == [main]


def test_collect_frames_works_on_page_without_frames():
    elements, frames = asyncio.run(collect_frames(SnapPage([])))
    assert elements == []
    assert len(frames) == 1


def test_collect_frames_drops_landing_chrome_when_form_lives_in_iframe():
    main = SnapFrame([_snap_el(0, "button", "Меню"), _snap_el(1, "button", "Блог")])
    embed = SnapFrame([_snap_el(0, "text", "Имя"), _snap_el(1, "button", "ОТПРАВИТЬ")],
                      box={"width": 800, "height": 600})
    elements, frames = asyncio.run(collect_frames(SnapPage([main, embed])))
    assert [el["label"] for el in elements] == ["Имя", "ОТПРАВИТЬ"]
    assert frames == [embed]


def test_collect_frames_keeps_main_frame_when_it_has_fields_too():
    main = SnapFrame([_snap_el(0, "text", "Имя")])
    embed = SnapFrame([_snap_el(0, "text", "Чат")], box={"width": 300, "height": 400})
    elements, frames = asyncio.run(collect_frames(SnapPage([main, embed])))
    assert len(elements) == 2
    assert frames == [main, embed]
