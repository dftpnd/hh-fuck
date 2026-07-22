import asyncio

from autopilot.store import Store
from autopilot.tasks.relay import ReplyRelay


def test_notify_target_roundtrip(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        store.record_notify_target(1001, "back", "chat-42")
        assert store.notify_target(1001) == ("back", "chat-42")
        assert store.notify_target(9999) is None
    finally:
        store.close()


def test_enqueue_dedup_and_pending(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        assert store.enqueue_reply(5, "back", "chat-42", "привет") is True
        assert store.enqueue_reply(5, "back", "chat-42", "привет") is False
        assert len(store.pending_replies("back")) == 1
        assert store.pending_replies("llm") == []
        store.mark_reply_delivered(5)
        assert store.pending_replies("back") == []
    finally:
        store.close()


def test_offset_roundtrip(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        assert store.tg_offset() == 0
        store.set_tg_offset(77)
        assert store.tg_offset() == 77
    finally:
        store.close()


class FakeTransport:
    def __init__(self, updates):
        self.updates = updates
        self.offset_seen = None

    async def get_updates(self, offset):
        self.offset_seen = offset
        return self.updates


def _reply(uid, reply_to, text):
    return {
        "update_id": uid,
        "message": {"text": text, "reply_to_message": {"message_id": reply_to}},
    }


def test_poll_enqueues_only_replies_to_known_pings(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        store.record_notify_target(500, "back", "chat-42")
        tx = FakeTransport([
            _reply(10, 500, "Здравствуйте, давайте в четверг"),
            _reply(11, 999, "ответ на неизвестный пинг"),
            {"update_id": 12, "message": {"text": "просто сообщение боту"}},
        ])
        n = asyncio.run(ReplyRelay(tx, store).poll_and_enqueue())
        assert n == 1
        pend = store.pending_replies("back")
        assert len(pend) == 1
        assert pend[0].text == "Здравствуйте, давайте в четверг"
        assert pend[0].chat_id == "chat-42"
        assert store.tg_offset() == 13
        assert tx.offset_seen == 0
    finally:
        store.close()


def test_poll_advances_offset_even_without_matches(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        tx = FakeTransport([{"update_id": 30, "message": {"text": "мимо"}}])
        n = asyncio.run(ReplyRelay(tx, store).poll_and_enqueue())
        assert n == 0
        assert store.tg_offset() == 31
    finally:
        store.close()
