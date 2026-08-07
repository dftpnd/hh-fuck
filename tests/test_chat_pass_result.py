"""run_once чата возвращает число обработанных диалогов.

Ноль за целый проход = чат разобран: фаза чата завершает процесс, и виджет ведёт
ход дальше (иначе цикл пережидал 30-минутную крышку на пустом чате).
"""
import asyncio

from autopilot.tasks.chat import ChatResponder


class _StubAdapter:
    async def open_chat(self):
        pass

    async def set_unread_filter(self, on):
        pass


def _responder(sweeps):
    r = ChatResponder.__new__(ChatResponder)
    r._adapter = _StubAdapter()
    r._store = type("S", (), {"chat_states": lambda self: {}})()
    r._reminder = None  # напоминалка о зависших чатах здесь не проверяется
    it = iter(sweeps)

    async def fake_sweep(*, skip_old, use_fingerprint):
        return next(it)

    r._sweep = fake_sweep
    return r


def test_run_once_returns_total_acted():
    r = _responder([(5, 2, 0), (10, 3, 4)])
    assert asyncio.run(r.run_once()) == 5


def test_run_once_zero_when_nothing_to_answer():
    r = _responder([(4, 0, 0), (12, 0, 9)])
    assert asyncio.run(r.run_once()) == 0
