"""Открыть в браузере чаты, которые ждут моего ответа.

Список берётся из непогашенных TG-пингов (`Store.pending_notify_chats`), окно —
на каждый аккаунт: у профилей разные persistent-профили Chromium, и один
user_data_dir нельзя делить между процессами. Окна живут, пока я их не закрою.
"""
from __future__ import annotations

import asyncio

from loguru import logger

from ..browser import BrowserSession
from ..config import Settings, profile_browser_dir
from ..store import PendingChat, Store
from .notifier import CHAT_URL


def chats_by_profile(
    pending: list[PendingChat], profile: str | None = None
) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for item in pending:
        if profile and item.profile != profile:
            continue
        groups.setdefault(item.profile, []).append(CHAT_URL.format(id=item.chat_id))
    return groups


async def open_tabs(session, urls: list[str]) -> None:
    """Развесить чаты по вкладкам одного окна и ждать, пока окно не закроют."""
    closed = asyncio.Event()
    session.context.on("close", lambda _: closed.set())
    first = True
    for url in urls:
        page = await session.page() if first else await session.context.new_page()
        first = False
        try:
            await page.goto(url, wait_until="domcontentloaded")
        except Exception:  # noqa: BLE001 — мёртвый чат не должен рушить остальные вкладки
            logger.exception("Не открылся чат {}", url)
    await closed.wait()


async def _open_window(settings: Settings, profile: str, urls: list[str]) -> None:
    async with BrowserSession(
        profile_browser_dir(settings, profile),
        headless=False,
        slow_mo_ms=0,
    ) as session:
        logger.info("Профиль {}: открываю чатов — {}", profile, len(urls))
        await open_tabs(session, urls)
    logger.info("Профиль {}: окно закрыто", profile)


async def open_pending_chats(
    settings: Settings, store: Store, profile: str | None = None
) -> int:
    groups = chats_by_profile(store.pending_notify_chats(), profile)
    if not groups:
        logger.info("Чатов, ждущих ответа, нет")
        return 0
    await asyncio.gather(
        *[_open_window(settings, name, urls) for name, urls in groups.items()]
    )
    return sum(len(urls) for urls in groups.values())
