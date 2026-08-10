"""Playwright-сессия с persistent-профилем.

Persistent context хранит куки/логин на диске (data/browser-profile),
поэтому авторизоваться на сайте нужно один раз вручную командой
`autopilot login`, дальше сессия переиспользуется.
"""
from __future__ import annotations

import os
from pathlib import Path

from loguru import logger
from playwright.async_api import BrowserContext, Page, async_playwright


WINDOW_CLASS = "autopilot-browser"


class BrowserSession:
    def __init__(
        self, profile_dir: Path, headless: bool, slow_mo_ms: int = 0
    ) -> None:
        self._profile_dir = profile_dir
        self._headless = headless
        # Пауза (мс) перед каждым действием Playwright — чтобы человек успевал
        # видеть, что делает бот. На ручной логин не влияет.
        self._slow_mo_ms = slow_mo_ms
        self._pw = None
        self._context: BrowserContext | None = None

    async def __aenter__(self) -> "BrowserSession":
        self._profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = await async_playwright().start()
        # Реалистичное окружение: обычная локаль/таймзона/размер окна — чтобы
        # выглядеть как живой пользователь, а не headless-автомат.
        self._context = await self._pw.chromium.launch_persistent_context(
            user_data_dir=str(self._profile_dir),
            headless=self._headless,
            slow_mo=self._slow_mo_ms,
            locale="ru-RU",
            timezone_id="Europe/Moscow",
            # viewport=None: окно ведёт себя как обычное окно браузера (не фикс. вьюпорт),
            # чтобы окна поиска и чата можно было развести по экрану.
            viewport=None,
            # locale= выше влияет только на страницу (Accept-Language,
            # navigator.language). Язык интерфейса Chromium под Linux берётся
            # из LANGUAGE/LC_ALL/LANG (--lang там не работает), а система у нас
            # английская — поэтому русский UI задаём переменной окружения.
            env={**os.environ, "LANGUAGE": "ru_RU:ru"},
            args=[
                "--disable-blink-features=AutomationControlled",
                # Отдельный класс окна: под Wayland --window-position не работает,
                # позицию/размер запоминает KWin-правило по этому классу
                # (scripts/install-kwin-browser-rule.sh).
                f"--class={WINDOW_CLASS}",
                "--window-size=1280,980",
            ],
        )
        # Прячем navigator.webdriver — самый явный признак автоматизации.
        await self._context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        logger.info(
            "Браузер запущен (headless={}, slow_mo={}мс)",
            self._headless,
            self._slow_mo_ms,
        )
        return self

    async def __aexit__(self, *exc) -> None:
        if self._context:
            await self._context.close()
        if self._pw:
            await self._pw.stop()

    @property
    def context(self) -> BrowserContext:
        assert self._context is not None, "Сессия не запущена"
        return self._context

    async def page(self) -> Page:
        """Вернуть первую вкладку или создать новую."""
        ctx = self.context
        if ctx.pages:
            return ctx.pages[0]
        return await ctx.new_page()
