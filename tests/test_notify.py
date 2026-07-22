import asyncio

from autopilot.notify import (
    TelegramNotifier,
    notifications_enabled,
    set_notifications_enabled,
)


def test_disabled_when_no_token_or_chat_id():
    assert TelegramNotifier("", "123").enabled is False
    assert TelegramNotifier("tok", "").enabled is False
    assert TelegramNotifier("tok", "123").enabled is True


def test_send_noop_when_disabled():
    n = TelegramNotifier("", "")
    assert asyncio.run(n.send("привет")) is None  # не должно пытаться слать в сеть


def test_get_updates_noop_when_disabled():
    n = TelegramNotifier("", "")
    assert asyncio.run(n.get_updates(0)) == []


def test_toggle_flag_roundtrip(tmp_path):
    assert notifications_enabled(tmp_path) is True  # нет файла → включено
    set_notifications_enabled(tmp_path, False)
    assert notifications_enabled(tmp_path) is False
    set_notifications_enabled(tmp_path, True)
    assert notifications_enabled(tmp_path) is True


def test_enabled_on_broken_json(tmp_path):
    (tmp_path / "notify.json").write_text("{not json", encoding="utf-8")
    assert notifications_enabled(tmp_path) is True  # fail-open
