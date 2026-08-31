"""Разово отписать в чат, что форма заполнена (для чатов, где форму отправили
старым кодом без уведомления). Реально отправляет сообщение (dry_run из .env)."""
import asyncio
import sys

from autopilot.browser import BrowserSession
from autopilot.config import Settings, load_site_bundle
from autopilot.orchestrator import _build

CHAT_ID = sys.argv[1] if len(sys.argv) > 1 else "5449530992"


async def main() -> None:
    settings = Settings()
    # Оверлей профиля обязателен: в нём target_role, без которого конфиг с
    # включённым порогом судьи заголовка не валиден (см. SiteBundle).
    bundle = load_site_bundle(
        settings.config_path,
        settings.config_path.parent / "profiles" / f"{settings.profile_name}.yaml",
    )
    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        chat, _l, store = await _build(session, settings, bundle)
        try:
            await chat._adapter.open_chat()
            await chat._adapter.read_chat(CHAT_ID)  # открыть нужный чат
            await chat._forms._notify_filled(CHAT_ID)
        finally:
            store.close()


asyncio.run(main())
