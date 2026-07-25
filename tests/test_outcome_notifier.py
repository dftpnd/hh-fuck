import asyncio
from dataclasses import dataclass

from autopilot.store import Store
from autopilot.tasks.notifier import OutcomeNotifier


@dataclass
class Entry:
    id: str = "555"
    title: str = "Backend-разработчик"
    employer: str = "ООО Ромашка"
    status: str = "собеседование"
    when_text: str = "17:48"
    rejected: bool = False


@dataclass
class Msg:
    id: str = "m1"
    author: str = "employer"
    text: str = "Приглашаем вас на собеседование в четверг"
    author_name: str = "Иван"


class FakeTransport:
    def __init__(self, ok=True, enabled=True):
        self.ok = ok
        self.enabled = enabled
        self.sent = []

    async def send(self, text):
        self.sent.append(text)
        return self.ok


class YesPositive:
    def is_positive(self, text):
        return True


class NoPositive:
    def is_positive(self, text):
        return False


def _notifier(tmp_path, transport, classifier):
    store = Store(tmp_path / "db.sqlite")
    return OutcomeNotifier(transport, store, classifier, "bulat", tmp_path), store


def test_interview_sends_once_and_dedups(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, NoPositive())
    try:
        asyncio.run(n.consider_interview(Entry(), Msg()))
        asyncio.run(n.consider_interview(Entry(), Msg()))  # повтор — дедуп
    finally:
        store.close()
    assert len(tr.sent) == 1
    assert "[bulat]" in tr.sent[0]
    assert "https://hh.ru/chat/555" in tr.sent[0]


def test_contacts_trigger(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, NoPositive())
    try:
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="тг @hr_ivan_company")))
    finally:
        store.close()
    assert len(tr.sent) == 1
    assert "Оставлены контакты" in tr.sent[0]


def test_positive_trigger_via_llm(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, YesPositive())
    try:
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="Хотим пригласить вас")))
    finally:
        store.close()
    assert len(tr.sent) == 1
    assert "Позитивный ответ" in tr.sent[0]


def test_form_link_surfaced_in_ping(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, YesPositive())
    try:
        asyncio.run(n.consider_message(
            Entry(status=""),
            Msg(text="Спасибо! Заполните, пожалуйста, анкету: https://forms.yandex.ru/u/abc/"),
        ))
    finally:
        store.close()
    assert len(tr.sent) == 1
    assert "📋 Нужно заполнить форму: https://forms.yandex.ru/u/abc/" in tr.sent[0]


def test_no_form_line_when_no_form(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, YesPositive())
    try:
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="Хотим пригласить вас")))
    finally:
        store.close()
    assert len(tr.sent) == 1
    assert "Нужно заполнить форму" not in tr.sent[0]


def test_vacancy_and_resume_links(tmp_path):
    tr = FakeTransport()
    store = Store(tmp_path / "db.sqlite")
    store.record_application(
        "bulat", "42", "Backend-разработчик",
        "https://hh.ru/vacancy/42", "applied", None,
    )
    n = OutcomeNotifier(
        tr, store, NoPositive(), "bulat", tmp_path,
        resume_url="https://hh.ru/resume/abc",
    )
    try:
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="тг @hr_ivan_company")))
    finally:
        store.close()
    assert len(tr.sent) == 1
    body = tr.sent[0]
    assert "https://hh.ru/vacancy/42" in body
    assert "https://hh.ru/resume/abc" in body


def test_vacancy_link_omitted_when_no_application(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, NoPositive())
    try:
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="тг @hr_ivan_company")))
    finally:
        store.close()
    assert len(tr.sent) == 1
    assert "hh.ru/vacancy/" not in tr.sent[0]
    assert "анкета" not in tr.sent[0].lower()


def test_ping_records_notify_target(tmp_path):
    class IdTransport:
        enabled = True

        async def send(self, text):
            return 12345

    store = Store(tmp_path / "db.sqlite")
    n = OutcomeNotifier(IdTransport(), store, NoPositive(), "bulat", tmp_path)
    try:
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="тг @hr_ivan_company")))
    finally:
        store.close()
    store2 = Store(tmp_path / "db.sqlite")
    try:
        assert store2.notify_target(12345) == ("bulat", "555")
    finally:
        store2.close()


def test_disabled_toggle_blocks_send(tmp_path):
    from autopilot.notify import set_notifications_enabled

    set_notifications_enabled(tmp_path, False)
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, YesPositive())
    try:
        asyncio.run(n.consider_interview(Entry(), Msg()))
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="Хотим пригласить вас")))
    finally:
        store.close()
    assert tr.sent == []


def test_disabled_transport_skips_llm(tmp_path):
    class RecordingPositive:
        def __init__(self):
            self.calls = 0
        def is_positive(self, text):
            self.calls += 1
            return True

    tr = FakeTransport(enabled=False)
    clf = RecordingPositive()
    store = Store(tmp_path / "db.sqlite")
    n = OutcomeNotifier(tr, store, clf, "bulat", tmp_path)
    try:
        asyncio.run(n.consider_interview(Entry(), Msg()))
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="Хотим пригласить вас")))
    finally:
        store.close()
    assert tr.sent == []
    assert clf.calls == 0  # классификатор (LLM) не вызывается при выключенном транспорте


def test_failed_send_not_deduped(tmp_path):
    tr = FakeTransport(ok=False)  # отправка не удалась
    n, store = _notifier(tmp_path, tr, NoPositive())
    try:
        asyncio.run(n.consider_interview(Entry(), Msg()))
        tr.ok = True  # сеть починилась
        asyncio.run(n.consider_interview(Entry(), Msg()))  # должен повторить
    finally:
        store.close()
    assert len(tr.sent) == 2


def test_quote_sent_in_full_with_newlines(tmp_path):
    tr = FakeTransport()
    n, _ = _notifier(tmp_path, tr, YesPositive())
    long_text = "Здравствуйте!\nЭто длинное сообщение работодателя. " + "Детали. " * 100
    asyncio.run(n.consider_message(Entry(), Msg(text=long_text)))
    sent = tr.sent[0]
    assert sent.count("Детали.") == 100, "текст сообщения не должен обрезаться"
    assert "Здравствуйте!\nЭто длинное" in sent, "переносы строк сохраняются"
    assert "…»" not in sent
