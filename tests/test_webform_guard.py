import asyncio

from autopilot.site.webform import guard
from autopilot.site.webform.guard import origin_of, should_block_submission


class FakeRequest:
    def __init__(self, method, resource_type, url):
        self.method = method
        self.resource_type = resource_type
        self.url = url


class FakeRoute:
    def __init__(self, request):
        self.request = request
        self.aborted = False
        self.continued = False

    async def abort(self):
        self.aborted = True

    async def continue_(self):
        self.continued = True


class FakePage:
    def __init__(self):
        self.init_scripts = []
        self.routes = []

    async def add_init_script(self, script):
        self.init_scripts.append(script)

    async def route(self, pattern, handler):
        self.routes.append((pattern, handler))


def test_blocks_post_document():
    assert should_block_submission("POST", "document")


def test_blocks_xhr_case_insensitive_method():
    assert should_block_submission("post", "xhr")


def test_blocks_fetch_other_write_method():
    assert should_block_submission("PUT", "fetch")


def test_blocks_regardless_of_origin():
    assert should_block_submission("POST", "xhr")


def test_allows_get_navigation():
    assert not should_block_submission("GET", "document")


def test_allows_get_xhr():
    assert not should_block_submission("GET", "xhr")


def test_allows_static_assets_even_on_post():
    assert not should_block_submission("POST", "image")
    assert not should_block_submission("GET", "stylesheet")


def test_origin_of_extracts_scheme_and_host():
    assert origin_of("https://jobs.example.com/apply?x=1#frag") == "https://jobs.example.com"


def test_origin_of_empty_for_garbage():
    assert origin_of("") == ""
    assert origin_of("not a url") == ""


def test_install_adds_init_script_and_route():
    page = FakePage()
    asyncio.run(guard.install(page))
    assert page.init_scripts == [guard.INIT_SCRIPT]
    assert len(page.routes) == 1


def test_installed_handler_aborts_matching_request():
    page = FakePage()
    asyncio.run(guard.install(page))
    _, handler = page.routes[0]
    route = FakeRoute(FakeRequest("POST", "document", "https://jobs.example.com/apply"))
    asyncio.run(handler(route))
    assert route.aborted
    assert not route.continued


def test_installed_handler_aborts_cross_origin_ats_widget():
    page = FakePage()
    asyncio.run(guard.install(page))
    _, handler = page.routes[0]
    route = FakeRoute(FakeRequest("POST", "fetch", "https://api.greenhouse.io/v1/submit"))
    asyncio.run(handler(route))
    assert route.aborted
    assert not route.continued


def test_installed_handler_passes_get_navigation():
    page = FakePage()
    asyncio.run(guard.install(page))
    _, handler = page.routes[0]
    route = FakeRoute(FakeRequest("GET", "document", "https://jobs.example.com/apply"))
    asyncio.run(handler(route))
    assert route.continued
    assert not route.aborted
