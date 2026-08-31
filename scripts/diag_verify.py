"""Проверка фикса БЕЗ ОТПРАВКИ: форсим DRY_RUN=true (guard блокирует отправку),
напрямую зовём _handle_chat на застрявших чатах и смотрим, что маршрут теперь
доходит до ответа (в логе — «предложенный текст»), а не молча уходит в idle."""
import asyncio
import os

os.environ["DRY_RUN"] = "true"  # ДО создания Settings — отправки не будет

from autopilot.browser import BrowserSession
from autopilot.config import Settings, load_site_bundle
from autopilot.orchestrator import _build

STUCK = {"5449552886", "5449599097"}


async def main() -> None:
    settings = Settings()
    assert settings.dry_run, "DRY_RUN не включился — прерываю, чтобы не отправить"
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
            for e in entries:
                if e.id in STUCK:
                    state = await chat._handle_chat(e)
                    print(f">>> chat {e.id} ({e.employer}) -> state={state}")
        finally:
            store.close()


asyncio.run(main())
