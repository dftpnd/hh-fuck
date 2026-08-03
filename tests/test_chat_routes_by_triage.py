"""Маршрутизация _handle_chat по вердикту триажа: отвечаем сами / зовём пользователя /
молчим. Живой рекрутёр больше не стоп-кран: на отвечаемый вопрос отвечаем и ему."""
import asyncio
from dataclasses import dataclass, field

from autopilot.tasks.chat import ChatResponder, ChatState
from autopilot.tasks.triage import ANSWERABLE, NEEDS_USER, NOISE


@dataclass
class Entry:
    id: str = "555"
    title: str = "Backend-разработчик"
    employer: str = "ООО Ромашка"
    status: str = ""
    when_text: str = "17:48"
    rejected: bool = False


@dataclass
class Msg:
    id: str = "m1"
    author: str = "employer"
    text: str = "Готовы ли выполнить тестовое задание?"
    author_name: str = "Аделина"


class FakeStore:
    def __init__(self):
        self.marked = []

    def message_seen(self, mid):
        return False

    def mark_message(self, mid):
        self.marked.append(mid)


class FakeNotifier:
    def __init__(self):
        self.pinged = []

    async def consider_message(self, entry, last):
        self.pinged.append(last.text)


class FakeDialog:
    def __init__(self):
        self.answered = []

    async def respond(self, chat_id, messages):
        self.answered.append(messages[-1].text)
        return True


@dataclass
class FakeAdapter:
    messages: list = field(default_factory=list)

    async def read_chat(self, chat_id):
        return self.messages


def _responder(route, messages):
    r = ChatResponder.__new__(ChatResponder)
    r._adapter = FakeAdapter(messages)
    r._store = FakeStore()
    r._notify = FakeNotifier()
    r._dialog = FakeDialog()
    r._rejection = type("R", (), {"is_rejection": lambda self, t: False})()
    r._triage = type("T", (), {"classify": lambda self, msgs: route})()
    return r


def test_answerable_question_from_human_goes_to_dialog():
    r = _responder(ANSWERABLE, [Msg()])
    assert asyncio.run(r._handle_chat(Entry())) == ChatState.ANSWERED
    assert r._dialog.answered == ["Готовы ли выполнить тестовое задание?"]
    assert r._notify.pinged == []


def test_needs_user_pings_and_stops():
    r = _responder(NEEDS_USER, [Msg(text="Напишите удобные слоты для созвона")])
    assert asyncio.run(r._handle_chat(Entry())) == ChatState.HUMAN
    assert r._notify.pinged == ["Напишите удобные слоты для созвона"]
    assert r._dialog.answered == []
    assert r._store.marked == ["m1"]


def test_noise_is_silent():
    r = _responder(NOISE, [Msg(text="Продолжаем рассматривать кандидатов")])
    assert asyncio.run(r._handle_chat(Entry())) == ChatState.IDLE
    assert r._notify.pinged == []
    assert r._dialog.answered == []
    assert r._store.marked == ["m1"]


def test_contacts_ping_without_triage():
    r = _responder(ANSWERABLE, [Msg(text="Пишите мне в телеграм @alex_burlachev")])
    r._triage = type("T", (), {"classify": lambda self, msgs: 1 / 0})()  # не должен зваться
    assert asyncio.run(r._handle_chat(Entry())) == ChatState.HUMAN
    assert r._notify.pinged == ["Пишите мне в телеграм @alex_burlachev"]


def test_rejection_wins_over_triage():
    r = _responder(ANSWERABLE, [Msg(text="К сожалению, отказ")])
    r._rejection = type("R", (), {"is_rejection": lambda self, t: True})()
    r._adapter.leave_chat = _noop
    assert asyncio.run(r._handle_chat(Entry())) == ChatState.LEFT
    assert r._notify.pinged == []


async def _noop():
    return None
