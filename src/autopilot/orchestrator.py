"""Сборка компонентов и планировщик проходов."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from loguru import logger

from .answerer import QuestionAnswerer
from .browser import BrowserSession
from .config import Settings, SiteBundle
from .llm import QwenBrain
from .reviewer import LetterReviewer
from .site import ADAPTERS
from .store import Store
from .tasks import ActionGuard, ChatResponder, ListingHunter


async def _build(session: BrowserSession, settings: Settings, bundle: SiteBundle):
    page = await session.page()
    try:
        adapter_cls = ADAPTERS[bundle.site.name]
    except KeyError:
        raise ValueError(
            f"Неизвестный site.name='{bundle.site.name}'. Доступны: {', '.join(ADAPTERS)}"
        )
    adapter = adapter_cls(page, bundle.site)
    brain = QwenBrain(settings)
    store = Store(settings.db_path)
    guard = ActionGuard(settings.dry_run, settings.require_approval)

    reviewer = LetterReviewer(brain, bundle.prompts.letter_review, bundle.contacts)
    answerer = QuestionAnswerer(
        brain, bundle.prompts.question_answer, bundle.prompts.question_review
    )

    chat = ChatResponder(adapter, brain, store, guard, bundle.prompts)
    listings = ListingHunter(
        adapter, brain, store, guard, bundle.prompts, bundle.listings_filter,
        reviewer, answerer,
    )
    return chat, listings, store


async def run_once(settings: Settings, bundle: SiteBundle) -> None:
    """Один проход: чат + объявления. Удобно для отладки."""
    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        chat, listings, store = await _build(session, settings, bundle)
        try:
            if bundle.site.chat_cleanup_on_start:
                await _safe(chat.cleanup_stale)()
            await chat.run_once()
            await listings.run_once()
        finally:
            store.close()


async def run_cleanup(settings: Settings, bundle: SiteBundle, dry_run: bool = False) -> None:
    """Разовая очистка списка диалогов: выйти из отказов и чатов старше 2 недель.

    dry_run=True — только показать список кандидатов, ничего не закрывая.
    """
    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        chat, _listings, store = await _build(session, settings, bundle)
        try:
            await chat.cleanup_stale(dry_run=dry_run)
        finally:
            store.close()


async def run_forever(settings: Settings, bundle: SiteBundle) -> None:
    """Периодические проходы по расписанию из конфига."""
    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        chat, listings, store = await _build(session, settings, bundle)
        # Стартовая очистка списка: выйти из отказов и диалогов старше 2 недель.
        if bundle.site.chat_cleanup_on_start:
            await _safe(chat.cleanup_stale)()
        # Общий замок браузера: чат и листинги НЕ работают одновременно (один
        # браузер/окна). Сначала всегда отрабатывает чат, затем — отклики на вакансии.
        browser_lock = asyncio.Lock()
        scheduler = AsyncIOScheduler()
        # coalesce=True: если проход не успел — не копить очередь
        scheduler.add_job(
            _safe(_serial(chat.run_once, browser_lock)),
            "interval",
            seconds=bundle.site.chat_poll_seconds,
            coalesce=True,
            max_instances=1,
            next_run_time=datetime.now(),
        )
        scheduler.add_job(
            _safe(_serial(listings.run_once, browser_lock)),
            "interval",
            seconds=bundle.site.listings_poll_seconds,
            coalesce=True,
            max_instances=1,
            # первый проход листингов — чуть позже чата, чтобы чат занял замок первым
            # (порядок: сначала чаты, затем отклики на вакансии).
            next_run_time=datetime.now() + timedelta(seconds=10),
        )
        scheduler.start()
        logger.info(
            "Автопилот запущен. Порядок: сначала чаты, затем отклики. "
            "Листинги каждые {}с. dry_run={}",
            bundle.site.listings_poll_seconds,
            settings.dry_run,
        )
        try:
            await asyncio.Event().wait()  # держим loop живым
        finally:
            scheduler.shutdown(wait=False)
            store.close()


def _serial(coro_fn, lock: asyncio.Lock):
    """Обёртка: проход захватывает общий замок браузера (без конкуренции чат/листинги)."""

    async def wrapper():
        async with lock:
            await coro_fn()

    return wrapper


def _safe(coro_fn):
    """Обёртка: ошибка в одном проходе не должна ронять весь процесс."""

    async def wrapper():
        try:
            await coro_fn()
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка в задаче — продолжаем")

    return wrapper
