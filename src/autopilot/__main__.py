"""CLI автопилота.

Команды:
  autopilot login   — открыть браузер (headful) для ручной авторизации на сайте.
                      Логин сохранится в persistent-профиле, повторно не нужен.
  autopilot once    — один проход (чат + объявления). Для отладки селекторов.
  autopilot run     — постоянная работа по расписанию.
  autopilot cleanup — выйти из чатов с отказом и старше 2 недель (--dry: только показать).
"""
from __future__ import annotations

import argparse
import asyncio

from loguru import logger

from .browser import BrowserSession
from .config import Settings, load_site_bundle
from .logging_setup import setup_logging
from .orchestrator import run_cleanup, run_forever, run_once


async def _login(settings: Settings) -> None:
    # headless принудительно выключаем: логинимся руками
    async with BrowserSession(
        settings.browser_profile_dir, headless=False, slow_mo_ms=settings.browser_slow_mo_ms
    ) as session:
        page = await session.page()
        await page.goto(settings.site_url)
        logger.info(
            "Авторизуйтесь в открытом окне. Когда закончите — нажмите Enter здесь."
        )
        await asyncio.to_thread(input, "")


def main() -> None:
    parser = argparse.ArgumentParser(prog="autopilot")
    parser.add_argument(
        "command", choices=["login", "once", "run", "cleanup"], help="что делать"
    )
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument(
        "--dry", action="store_true",
        help="cleanup: только показать список чатов на выход, ничего не закрывая",
    )
    args = parser.parse_args()

    setup_logging(args.log_level)
    settings = Settings()

    if args.command == "login":
        asyncio.run(_login(settings))
        return

    bundle = load_site_bundle(settings.config_path)
    if args.command == "once":
        asyncio.run(run_once(settings, bundle))
    elif args.command == "cleanup":
        asyncio.run(run_cleanup(settings, bundle, dry_run=args.dry))
    else:
        asyncio.run(run_forever(settings, bundle))


if __name__ == "__main__":
    main()
