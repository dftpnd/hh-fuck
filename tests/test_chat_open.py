import asyncio

from autopilot.config import Settings, profile_browser_dir
from autopilot.store import Store
from autopilot.tasks import chat_open
from autopilot.tasks.chat_state import ChatState


def _store_with_pending(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.record_notify_target(1001, "back", "chat-42")
    store.record_notify_target(1002, "llm", "chat-7")
    store.record_notify_target(1003, "back", "chat-99")
    store.set_chat_state("chat-99", ChatState.ANSWERED, "fp")
    return store


def test_groups_open_urls_by_profile(tmp_path):
    store = _store_with_pending(tmp_path)
    try:
        groups = chat_open.chats_by_profile(store.pending_notify_chats())
        assert groups == {
            "llm": ["https://hh.ru/chat/chat-7"],
            "back": ["https://hh.ru/chat/chat-42"],
        }
    finally:
        store.close()


def test_profile_filter(tmp_path):
    store = _store_with_pending(tmp_path)
    try:
        groups = chat_open.chats_by_profile(store.pending_notify_chats(), profile="back")
        assert groups == {"back": ["https://hh.ru/chat/chat-42"]}
    finally:
        store.close()


def test_profile_browser_dir_maps_accounts():
    settings = Settings()
    assert profile_browser_dir(settings, "fullstack") == settings.browser_profile_dir
    assert profile_browser_dir(settings, None) == settings.browser_profile_dir
    assert profile_browser_dir(settings, "back") == (
        settings.db_path.parent / "profiles" / "back" / "browser-profile"
    )


class FakePage:
    def __init__(self, sink):
        self._sink = sink

    async def goto(self, url, **kwargs):
        self._sink.append(url)


class FakeContext:
    def __init__(self, sink):
        self._sink = sink
        self._handlers = {}

    async def new_page(self):
        return FakePage(self._sink)

    def on(self, event, handler):
        self._handlers[event] = handler

    def close_window(self):
        self._handlers["close"](self)


class FakeSession:
    def __init__(self):
        self.opened = []
        self.context = FakeContext(self.opened)

    async def page(self):
        return FakePage(self.opened)


def test_open_tabs_opens_every_url_and_waits_for_close():
    session = FakeSession()
    urls = ["https://hh.ru/chat/a", "https://hh.ru/chat/b"]

    async def scenario():
        task = asyncio.ensure_future(chat_open.open_tabs(session, urls))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert session.opened == urls
        session.context.close_window()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(scenario())


def test_open_tabs_survives_dead_chat():
    session = FakeSession()

    class Broken(FakePage):
        async def goto(self, url, **kwargs):
            raise RuntimeError("net::ERR_ABORTED")

    session.context.new_page = lambda: _wrap(Broken(session.opened))

    async def _wrap(page):
        return page

    async def scenario():
        task = asyncio.ensure_future(
            chat_open.open_tabs(session, ["https://hh.ru/chat/a", "https://hh.ru/chat/b"])
        )
        for _ in range(4):
            await asyncio.sleep(0)
        assert session.opened == ["https://hh.ru/chat/a"]
        session.context.close_window()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(scenario())
