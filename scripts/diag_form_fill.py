"""Тест заполнения формы БЕЗ ОТПРАВКИ: DRY_RUN=true → form_submit=off. Прогоняет
реальный путь чата с формой (ТермоСфера) и показывает, как gform идёт по секциям."""
import asyncio
import os

os.environ["DRY_RUN"] = "true"

from autopilot.browser import BrowserSession
from autopilot.config import Settings, load_site_bundle
from autopilot.orchestrator import _build

CHAT_ID = "5449530992"


async def main() -> None:
    settings = Settings()
    assert settings.dry_run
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
            entries = await chat._adapter.chat_list_entries(recent_only=True)
            entry = next((e for e in entries if e.id == CHAT_ID), None)
            if entry is None:
                print("чат не найден в списке")
                return
            state = await chat._handle_chat(entry)
            print(f">>> state={state}")
        finally:
            store.close()


asyncio.run(main())
