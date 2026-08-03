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


def test_blocks_post_document_same_origin():
    assert should_block_submission(
        "POST", "document", "https://jobs.example.com/apply", "https://jobs.example.com"
    )


def test_blocks_xhr_same_origin():
    assert should_block_submission(
        "post", "xhr", "https://jobs.example.com/api/submit", "https://jobs.example.com"
    )


def test_blocks_fetch_same_origin():
    assert should_block_submission(
        "PUT", "fetch", "https://jobs.example.com/api/submit", "https://jobs.example.com"
    )


def test_allows_get_navigation():
    assert not should_block_submission(
        "GET", "document", "https://jobs.example.com/apply", "https://jobs.example.com"
    )


def test_allows_get_xhr():
    assert not should_block_submission(
        "GET", "xhr", "https://jobs.example.com/api/state", "https://jobs.example.com"
    )


def test_allows_static_assets_even_on_post():
    assert not should_block_submission(
        "POST", "image", "https://jobs.example.com/beacon.gif", "https://jobs.example.com"
    )
    assert not should_block_submission(
        "GET", "stylesheet", "https://jobs.example.com/style.css", "https://jobs.example.com"
    )


def test_allows_cross_origin_post():
    assert not should_block_submission(
        "POST", "xhr", "https://analytics.example.net/collect", "https://jobs.example.com"
    )


def test_no_origin_blocks_nothing():
    assert not should_block_submission("POST", "document", "https://jobs.example.com/apply", "")


def test_origin_of_extracts_scheme_and_host():
    assert origin_of("https://jobs.example.com/apply?x=1#frag") == "https://jobs.example.com"


def test_origin_of_empty_for_garbage():
    assert origin_of("") == ""
    assert origin_of("not a url") == ""


def test_install_adds_init_script_and_route():
    page = FakePage()
    asyncio.run(guard.install(page, "https://jobs.example.com"))
    assert page.init_scripts == [guard.INIT_SCRIPT]
    assert len(page.routes) == 1


def test_installed_handler_aborts_matching_request():
    page = FakePage()
    asyncio.run(guard.install(page, "https://jobs.example.com"))
    _, handler = page.routes[0]
    route = FakeRoute(FakeRequest("POST", "document", "https://jobs.example.com/apply"))
    asyncio.run(handler(route))
    assert route.aborted
    assert not route.continued


def test_installed_handler_passes_get_navigation():
    page = FakePage()
    asyncio.run(guard.install(page, "https://jobs.example.com"))
    _, handler = page.routes[0]
    route = FakeRoute(FakeRequest("GET", "document", "https://jobs.example.com/apply"))
    asyncio.run(handler(route))
    assert route.continued
    assert not route.aborted


def test_box_origin_update_reroutes_after_redirect():
    page = FakePage()
    box = asyncio.run(guard.install(page, "https://short.example.com"))
    _, handler = page.routes[0]
    box["origin"] = "https://jobs.example.com"
    stale_origin_request = FakeRoute(
        FakeRequest("POST", "document", "https://short.example.com/apply")
    )
    real_origin_request = FakeRoute(
        FakeRequest("POST", "document", "https://jobs.example.com/apply")
    )
    asyncio.run(handler(stale_origin_request))
    asyncio.run(handler(real_origin_request))
    assert stale_origin_request.continued
    assert real_origin_request.aborted
