"""Проверка Telegram-уведомлений профиля.

Использование:
  uv run python scripts/notify_test.py [--profile <name>]

Если chat_id профиля пуст — печатает chat.id из getUpdates (напишите боту /start
из нужного аккаунта, затем запустите скрипт). Если задан — шлёт тестовое сообщение.
"""
import argparse
import asyncio

import httpx

from autopilot.__main__ import _apply_profile
from autopilot.config import Settings, load_site_bundle
from autopilot.notify import TelegramNotifier


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", default=None)
    args = parser.parse_args()

    settings = Settings()
    overlay = _apply_profile(settings, args.profile)
    bundle = load_site_bundle(settings.config_path, overlay)
    token = settings.telegram_bot_token
    chat_id = bundle.telegram_chat_id

    if not token:
        print("TELEGRAM_BOT_TOKEN пуст в .env — заполните и повторите.")
        return
    if not chat_id:
        print(f"telegram_chat_id профиля «{settings.profile_name}» пуст.")
        print("Напишите боту /start из нужного аккаунта, затем ищем chat.id:")
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"https://api.telegram.org/bot{token}/getUpdates"
            )
        for upd in resp.json().get("result", []):
            chat = (upd.get("message") or {}).get("chat") or {}
            if chat:
                print(f"  chat.id={chat.get('id')}  ({chat.get('username') or chat.get('title')})")
        print("Впишите нужный id в telegram_chat_id профиля.")
        return

    ok = await TelegramNotifier(token, chat_id).send(
        f"🔔 Тест уведомлений автопилота (профиль {settings.profile_name})"
    )
    print("Отправлено." if ok else "Не удалось отправить — проверьте токен/chat_id.")


asyncio.run(main())
