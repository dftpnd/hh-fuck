import asyncio
from dataclasses import dataclass

from autopilot.store import Store
from autopilot.tasks.notifier import OutcomeNotifier


@dataclass
class Entry:
    id: str = "777"
    title: str = "Fullstack-разработчик"
    employer: str = "Маяк"
    status: str = ""
    when_text: str = "15:18"
    rejected: bool = False


class FakeTransport:
    def __init__(self, enabled=True, photo_ok=True):
        self.enabled = enabled
        self.photo_ok = photo_ok
        self.sent = []
        self.photos = []

    async def send(self, text):
        self.sent.append(text)
        return len(self.sent)

    async def send_photo(self, path, caption):
        self.photos.append((str(path), caption))
        return len(self.photos) if self.photo_ok else None


def _notifier(tmp_path, tr):
    store = Store(tmp_path / "db.sqlite")
    return OutcomeNotifier(tr, store, "fullstack", tmp_path), store


def test_submitted_ping_mentions_employer_and_form(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_submitted(Entry(), "https://x.test/f", 5))
    finally:
        store.close()
    assert len(tr.sent) == 1
    body = tr.sent[0]
    assert "Маяк" in body and "https://x.test/f" in body and "5" in body
    assert "[fullstack]" in body
    assert "https://hh.ru/chat/777" in body


def test_submitted_ping_dedups(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_submitted(Entry(), "https://x.test/f", 5))
        asyncio.run(n.notify_form_submitted(Entry(), "https://x.test/f", 5))
    finally:
        store.close()
    assert len(tr.sent) == 1


def test_stuck_sends_photo_with_reason(tmp_path):
    shot = tmp_path / "s.png"
    shot.write_bytes(b"png")
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_stuck(Entry(), "https://x.test/f", "на странице капча",
                                        str(shot)))
    finally:
        store.close()
    assert len(tr.photos) == 1
    path, caption = tr.photos[0]
    assert path == str(shot)
    assert "капча" in caption and "https://x.test/f" in caption


def test_stuck_without_shot_falls_back_to_text(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_stuck(Entry(), "https://x.test/f", "лимит шагов", ""))
    finally:
        store.close()
    assert tr.photos == []
    assert len(tr.sent) == 1
    assert "лимит шагов" in tr.sent[0]


def test_disabled_transport_sends_nothing(tmp_path):
    tr = FakeTransport(enabled=False)
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_submitted(Entry(), "https://x.test/f", 1))
        asyncio.run(n.notify_form_stuck(Entry(), "https://x.test/f", "капча", ""))
    finally:
        store.close()
    assert tr.sent == [] and tr.photos == []


def test_unsendable_shot_falls_back_to_text(tmp_path):
    """sendPhoto режет всё тяжелее 10 МБ; молча потерять «доделай руками» нельзя —
    чат уже помечен обработанным, второй попытки не будет."""
    shot = tmp_path / "s.png"
    shot.write_bytes(b"png")
    tr = FakeTransport(photo_ok=False)
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_stuck(Entry(), "https://x.test/f", "лимит шагов", str(shot)))
    finally:
        store.close()
    assert len(tr.photos) == 1
    assert len(tr.sent) == 1
    assert "лимит шагов" in tr.sent[0]


def test_text_fallback_still_marks_and_dedups(tmp_path):
    shot = tmp_path / "s.png"
    shot.write_bytes(b"png")
    tr = FakeTransport(photo_ok=False)
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_stuck(Entry(), "https://x.test/f", "лимит шагов", str(shot)))
        asyncio.run(n.notify_form_stuck(Entry(), "https://x.test/f", "лимит шагов", str(shot)))
    finally:
        store.close()
    assert len(tr.sent) == 1
