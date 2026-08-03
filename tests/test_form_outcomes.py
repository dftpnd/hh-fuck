import asyncio
from dataclasses import dataclass

from autopilot.store import Store
from autopilot.tasks.chat_forms import FormHandler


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

    async def fill_form(self, url, answer, submit, cv_path=None, brain=None, shot_dir=None):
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
    def complete(self, system, user):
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
        seen = store.message_seen("form:777")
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
