import asyncio
from dataclasses import dataclass

from autopilot.store import Store
from autopilot.tasks.chat_forms import FormHandler, form_key, legacy_form_key


@dataclass
class Entry:
    id: str = "777"
    title: str = "Fullstack-разработчик"
    employer: str = "Маяк"
    status: str = ""
    when_text: str = "15:18"
    rejected: bool = False


class FakeAdapter:
    def __init__(self, result):
        self.result = result
        self.sent = []
        self.can_send = True
        self.calls = []

    async def fill_form(self, url, answer, submit, cv_path=None, brain=None, shot_dir=None,
                        tag="form"):
        self.calls.append({"url": url, "tag": tag})
        return self.result

    async def can_send_text(self):
        return self.can_send

    async def send_chat_reply(self, text):
        self.sent.append(text)


class FakeNotifier:
    def __init__(self):
        self.ok = []
        self.stuck = []

    async def notify_form_submitted(self, entry, form_url, filled):
        self.ok.append((form_url, filled))

    async def notify_form_stuck(self, entry, form_url, reason, shot):
        self.stuck.append((form_url, reason, shot))


class FakeBrain:
    def complete(self, system, user, max_tokens=None):
        return "Максим"


class Prompts:
    chat_system = "sys"


def _handler(tmp_path, adapter, notifier, submit=True):
    store = Store(tmp_path / "db.sqlite")
    handler = FormHandler(adapter, FakeBrain(), store, Prompts(), form_submit=submit,
                          profile="fullstack", notifier=notifier)
    return handler, store


def _run(tmp_path, result, submit=True):
    adapter = FakeAdapter(result)
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier, submit)
    try:
        status = asyncio.run(handler.handle("777", "https://x.test/f", Entry()))
        seen = store.message_seen(form_key("777", "https://x.test/f"))
    finally:
        store.close()
    return status, seen, adapter, notifier


def test_submitted_writes_chat_and_pings(tmp_path):
    status, seen, adapter, notifier = _run(
        tmp_path, {"status": "submitted", "filled": 4, "reason": "", "shot": ""})
    assert status == "form_done"
    assert seen is True
    assert adapter.sent and "форму" in adapter.sent[0].lower()
    assert notifier.ok == [("https://x.test/f", 4)]
    assert notifier.stuck == []


def test_dry_run_filled_is_silent(tmp_path):
    status, seen, adapter, notifier = _run(
        tmp_path, {"status": "filled", "filled": 2, "reason": "", "shot": ""}, submit=False)
    assert status == "form_done"
    assert seen is True
    assert adapter.sent == []
    assert notifier.ok == [] and notifier.stuck == []


def test_stuck_pings_with_shot_and_stays_silent_in_chat(tmp_path):
    status, seen, adapter, notifier = _run(
        tmp_path, {"status": "stuck", "filled": 1, "reason": "на странице капча",
                   "shot": "/tmp/s.png"})
    assert status == "form_manual"
    assert seen is True
    assert adapter.sent == []
    assert notifier.stuck == [("https://x.test/f", "на странице капча", "/tmp/s.png")]


def test_error_retries_without_marking(tmp_path):
    status, seen, adapter, notifier = _run(
        tmp_path, {"status": "error", "filled": 0, "reason": "сбой браузера", "shot": ""})
    assert status == "retry"
    assert seen is False
    assert notifier.ok == [] and notifier.stuck == []


def test_second_call_is_deduped(tmp_path):
    adapter = FakeAdapter({"status": "submitted", "filled": 1, "reason": "", "shot": ""})
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier)
    try:
        asyncio.run(handler.handle("777", "https://x.test/f", Entry()))
        asyncio.run(handler.handle("777", "https://x.test/f", Entry()))
    finally:
        store.close()
    assert len(notifier.ok) == 1
    assert len(adapter.sent) == 1


def test_screenshot_tag_is_the_chat_id(tmp_path):
    _, _, adapter, _ = _run(
        tmp_path, {"status": "submitted", "filled": 1, "reason": "", "shot": ""})
    assert adapter.calls[0]["tag"] == "777"


def test_another_link_in_same_chat_is_still_handled(tmp_path):
    """Ключ дедупа — чат ПЛЮС ссылка: первая попавшаяся ссылка со словом «заполните»
    не должна съедать единственный слот чата."""
    adapter = FakeAdapter({"status": "submitted", "filled": 1, "reason": "", "shot": ""})
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier)
    try:
        asyncio.run(handler.handle("777", "https://blog.test/post", Entry()))
        asyncio.run(handler.handle("777", "https://x.test/anketa", Entry()))
    finally:
        store.close()
    assert [c["url"] for c in adapter.calls] == [
        "https://blog.test/post", "https://x.test/anketa"]


def test_same_link_in_same_chat_is_handled_once(tmp_path):
    adapter = FakeAdapter({"status": "submitted", "filled": 1, "reason": "", "shot": ""})
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier)
    try:
        asyncio.run(handler.handle("777", "https://x.test/anketa", Entry()))
        status = asyncio.run(handler.handle("777", "https://x.test/anketa/", Entry()))
    finally:
        store.close()
    assert len(adapter.calls) == 1
    assert status == "form_done"


def test_same_link_in_another_chat_is_handled(tmp_path):
    adapter = FakeAdapter({"status": "submitted", "filled": 1, "reason": "", "shot": ""})
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier)
    try:
        asyncio.run(handler.handle("777", "https://x.test/anketa", Entry()))
        asyncio.run(handler.handle("778", "https://x.test/anketa", Entry()))
    finally:
        store.close()
    assert len(adapter.calls) == 2


def test_legacy_chat_key_still_counts_as_handled(tmp_path):
    """В боевой БД лежат метки старого формата form:<chat_id> — по ним анкета уже
    уходила работодателю. Не прочитать их = отправить вторую."""
    adapter = FakeAdapter({"status": "submitted", "filled": 1, "reason": "", "shot": ""})
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier)
    try:
        store.mark_message(legacy_form_key("777"))
        status = asyncio.run(handler.handle("777", "https://x.test/f", Entry()))
    finally:
        store.close()
    assert status == "form_done"
    assert adapter.calls == []
    assert adapter.sent == []
    assert notifier.ok == [] and notifier.stuck == []


def test_legacy_key_of_another_chat_does_not_block(tmp_path):
    adapter = FakeAdapter({"status": "submitted", "filled": 1, "reason": "", "shot": ""})
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier)
    try:
        store.mark_message(legacy_form_key("778"))
        status = asyncio.run(handler.handle("777", "https://x.test/f", Entry()))
    finally:
        store.close()
    assert status == "form_done"
    assert len(adapter.calls) == 1


def test_new_runs_write_only_the_per_url_key(tmp_path):
    adapter = FakeAdapter({"status": "submitted", "filled": 1, "reason": "", "shot": ""})
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier)
    try:
        asyncio.run(handler.handle("777", "https://x.test/f", Entry()))
        new_seen = store.message_seen(form_key("777", "https://x.test/f"))
        legacy_seen = store.message_seen(legacy_form_key("777"))
    finally:
        store.close()
    assert new_seen is True
    assert legacy_seen is False
