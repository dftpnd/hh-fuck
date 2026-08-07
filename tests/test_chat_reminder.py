import asyncio
from dataclasses import dataclass

from autopilot.store import Store
from autopilot.tasks.chat import ChatState
from autopilot.tasks.chat_reminder import StaleChatReminder
from autopilot.tasks.notifier import OutcomeNotifier


@dataclass
class Entry:
    id: str = "555"
    title: str = "LLM-инженер"
    employer: str = "ООО Ромашка"
    status: str = "Напишите, пожалуйста, в ТГ @hr_ivan"
    when_text: str = "27.07"
    rejected: bool = False
    age_days: int = 3


class FakeAdapter:
    """Отдаёт заранее заданный список ячеек; чаты открывать не умеет — и не должен."""

    def __init__(self, entries):
        self.entries = entries
        self.calls = 0

    async def chat_list_entries(self, recent_only: bool = False):
        self.calls += 1
        assert recent_only is False, "напоминалке нужен весь список, а не свежие"
        return list(self.entries)


class FakeTransport:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.sent = []

    async def send(self, text):
        self.sent.append(text)
        return len(self.sent)  # message_id


def _reminder(tmp_path, entries, state=ChatState.HUMAN, chat_id="555"):
    store = Store(tmp_path / "db.sqlite")
    if state is not None:
        store.set_chat_state(chat_id, state, "fp", "ООО Ромашка", "LLM-инженер")
    tr = FakeTransport()
    notifier = OutcomeNotifier(tr, store, "llm", tmp_path)
    return StaleChatReminder(FakeAdapter(entries), store, notifier), store, tr


def test_reminds_about_stale_human_chat(tmp_path):
    rem, store, tr = _reminder(tmp_path, [Entry(age_days=3)])
    try:
        sent = asyncio.run(rem.run())
    finally:
        store.close()
    assert sent == 1
    assert len(tr.sent) == 1
    assert "3 дн" in tr.sent[0]
    assert "https://hh.ru/chat/555" in tr.sent[0]
    assert "[llm]" in tr.sent[0]


def test_fresh_chat_is_not_reminded(tmp_path):
    rem, store, tr = _reminder(tmp_path, [Entry(age_days=1)])
    try:
        assert asyncio.run(rem.run()) == 0
    finally:
        store.close()
    assert tr.sent == []


def test_too_old_chat_is_not_reminded(tmp_path):
    rem, store, tr = _reminder(tmp_path, [Entry(age_days=20)])
    try:
        assert asyncio.run(rem.run()) == 0
    finally:
        store.close()
    assert tr.sent == []


def test_interview_and_form_manual_are_reminded(tmp_path):
    for state in (ChatState.INTERVIEW, ChatState.FORM_MANUAL):
        rem, store, tr = _reminder(tmp_path / state, [Entry(age_days=4)], state=state)
        try:
            assert asyncio.run(rem.run()) == 1, state
        finally:
            store.close()


def test_states_where_ball_is_not_ours_are_skipped(tmp_path):
    for state in (ChatState.IDLE, ChatState.ANSWERED, ChatState.LEFT, ChatState.FINAL):
        rem, store, tr = _reminder(tmp_path / state, [Entry(age_days=4)], state=state)
        try:
            assert asyncio.run(rem.run()) == 0, state
        finally:
            store.close()
        assert tr.sent == []


def test_unknown_chat_is_skipped(tmp_path):
    """Чат, которого нет в БД (не обрабатывали) — не наша забота."""
    rem, store, tr = _reminder(tmp_path, [Entry(id="999", age_days=4)])
    try:
        assert asyncio.run(rem.run()) == 0
    finally:
        store.close()


def test_rejected_cell_is_skipped(tmp_path):
    rem, store, tr = _reminder(tmp_path, [Entry(age_days=4, rejected=True)])
    try:
        assert asyncio.run(rem.run()) == 0
    finally:
        store.close()


def test_repeat_within_window_dedups(tmp_path):
    rem, store, tr = _reminder(tmp_path, [Entry(age_days=3)])
    try:
        asyncio.run(rem.run())
        asyncio.run(rem.run())  # тот же день — второго пинга быть не должно
    finally:
        store.close()
    assert len(tr.sent) == 1


def test_next_window_rearms(tmp_path):
    """Через два дня — новый бакет дедупа, напоминание повторяется."""
    store = Store(tmp_path / "db.sqlite")
    store.set_chat_state("555", ChatState.HUMAN, "fp", "ООО Ромашка", "LLM-инженер")
    tr = FakeTransport()
    notifier = OutcomeNotifier(tr, store, "llm", tmp_path)
    try:
        for days in (2, 3, 4, 5, 6):
            rem = StaleChatReminder(FakeAdapter([Entry(age_days=days)]), store, notifier)
            asyncio.run(rem.run())
    finally:
        store.close()
    # окна 2-3, 4-5, 6-7 → ровно три напоминания
    assert len(tr.sent) == 3
    assert "2 дн" in tr.sent[0] and "4 дн" in tr.sent[1] and "6 дн" in tr.sent[2]


def test_disabled_transport_sends_nothing(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.set_chat_state("555", ChatState.HUMAN, "fp", "", "")
    tr = FakeTransport(enabled=False)
    rem = StaleChatReminder(
        FakeAdapter([Entry(age_days=3)]), store, OutcomeNotifier(tr, store, "llm", tmp_path)
    )
    try:
        assert asyncio.run(rem.run()) == 0
    finally:
        store.close()
    assert tr.sent == []
