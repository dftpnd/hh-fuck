"""Сборка компонентов и цикл проходов (чат → отклики → чат …)."""
from __future__ import annotations

import asyncio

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

    # form_submit: реально отправлять заполненную форму только вне dry-run.
    chat = ChatResponder(
        adapter, brain, store, guard, bundle.prompts,
        form_submit=not settings.dry_run, cv_path=settings.cv_path,
        form_facts=bundle.form_facts,
    )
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


# Пауза между проходами откликов внутри окна (чтобы не долбить выдачу подряд).
_LISTINGS_GAP_S = 60


async def run_forever(settings: Settings, bundle: SiteBundle) -> None:
    """Цикл фазами: чат (обработать всё) → отклики в течение окна → снова чат …

    Последовательно, без параллельности: сначала полностью отрабатываем чат, потом
    ~30 мин занимаемся откликами, затем возвращаемся в чат. Стартовая очистка чата —
    один раз до цикла.
    """
    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        chat, listings, store = await _build(session, settings, bundle)
        if bundle.site.chat_cleanup_on_start:
            await _safe(chat.cleanup_stale)()
        window = bundle.site.listings_window_seconds
        logger.info(
            "Автопилот запущен. Цикл: чат → отклики ~{}мин → чат … dry_run={}",
            max(1, window // 60), settings.dry_run,
        )
        try:
            while True:
                # 1) Чат: обработать всех, кто ждёт ответа (если пусто — быстро выходим).
                await _safe(chat.run_once)()
                # 2) Отклики в течение окна (~30 мин), потом снова в чат.
                await _listings_window(listings, window)
        finally:
            store.close()


async def _listings_window(listings, window_s: int) -> None:
    """Крутить проходы откликов ~window_s секунд, затем вернуться (в чат).

    Если два прохода подряд не дали новых откликов (лимит/пусто) — возвращаемся в чат
    раньше, не выжидая всё окно вхолостую.
    """
    loop = asyncio.get_event_loop()
    end = loop.time() + window_s
    idle = 0
    while loop.time() < end:
        handled = 0
        try:
            handled = await listings.run_once() or 0
        except Exception:  # noqa: BLE001 — проход откликов не должен ронять процесс
            logger.exception("Ошибка в проходе откликов — продолжаю")
        idle = idle + 1 if handled == 0 else 0
        if idle >= 2:
            logger.info("Отклики: новых нет — раньше возвращаюсь в чат")
            return
        remaining = end - loop.time()
        if remaining <= 0:
            break
        await asyncio.sleep(min(remaining, _LISTINGS_GAP_S))


def _safe(coro_fn):
    """Обёртка: ошибка в одном проходе не должна ронять весь процесс."""

    async def wrapper():
        try:
            await coro_fn()
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка в задаче — продолжаем")

    return wrapper
