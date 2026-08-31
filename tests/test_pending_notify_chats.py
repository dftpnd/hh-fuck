from autopilot.store import Store
from autopilot.tasks.chat_state import ChatState


def test_pending_lists_targets_until_answered(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        store.set_chat_state("chat-42", ChatState.HUMAN, "fp", "Кабанчик", "Go dev")
        store.record_notify_target(1001, "back", "chat-42")
        pending = store.pending_notify_chats()
        assert [(p.profile, p.chat_id) for p in pending] == [("back", "chat-42")]
        assert pending[0].employer == "Кабанчик"
        assert pending[0].title == "Go dev"
    finally:
        store.close()


def test_delivered_tg_reply_clears_chat(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        store.record_notify_target(1001, "back", "chat-42")
        store.record_notify_target(1002, "back", "chat-7")
        store.enqueue_reply(5, "back", "chat-42", "ок, готов")
        store.mark_reply_delivered(5)
        assert [p.chat_id for p in store.pending_notify_chats()] == ["chat-7"]
    finally:
        store.close()


def test_chat_pass_clears_when_user_no_longer_needed(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        store.record_notify_target(1001, "back", "chat-42")
        store.set_chat_state("chat-42", ChatState.HUMAN, "fp")
        assert len(store.pending_notify_chats()) == 1
        store.set_chat_state("chat-42", ChatState.ANSWERED, "fp2")
        assert store.pending_notify_chats() == []
    finally:
        store.close()


def test_form_manual_still_needs_user(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        store.record_notify_target(1001, "back", "chat-42")
        store.set_chat_state("chat-42", ChatState.FORM_MANUAL, "fp")
        assert len(store.pending_notify_chats()) == 1
    finally:
        store.close()


def test_one_row_per_chat_newest_first(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        store.record_notify_target(1001, "back", "chat-42")
        store.record_notify_target(1002, "back", "chat-42")
        store.record_notify_target(1003, "llm", "chat-7")
        pending = store.pending_notify_chats()
        assert [(p.profile, p.chat_id) for p in pending] == [
            ("llm", "chat-7"), ("back", "chat-42"),
        ]
    finally:
        store.close()


def test_chat_returning_to_human_rearms(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    try:
        store.record_notify_target(1001, "back", "chat-42")
        store.set_chat_state("chat-42", ChatState.ANSWERED, "fp")
        assert store.pending_notify_chats() == []
        store.set_chat_state("chat-42", ChatState.HUMAN, "fp2")
        assert [p.chat_id for p in store.pending_notify_chats()] == ["chat-42"]
    finally:
        store.close()
