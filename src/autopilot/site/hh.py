"""Адаптер hh.ru (HeadHunter) — фасад (GRASP Pure Fabrication) над двумя когезивными
наборами операций: чат (HhChatOps) и вакансии (HhListingsOps).

Реализует протокол SiteAdapter, делегируя вызовы соответствующему сотруднику. Оба
работают в одном browser-контексте: окно поиска (главная страница) — для вакансий,
отдельное окно — для чата. Селекторы hh (data-qa) и хелперы — в hh_selectors.
"""
from __future__ import annotations

from typing import Callable

from playwright.async_api import Page

from ..config import SiteConfig
from .base import ChatEntry, ChatMessage, Listing
from .hh_chat import HhChatOps
from .hh_listings import HhListingsOps


class HhAdapter:
    def __init__(self, page: Page, cfg: SiteConfig) -> None:
        self._chat = HhChatOps(page, cfg)
        self._listings = HhListingsOps(page, cfg)

    # --- чат (делегирование в HhChatOps) ---
    async def open_chat(self) -> None:
        await self._chat.open_chat()

    async def chat_ids(self) -> list[str]:
        return await self._chat.chat_ids()

    async def chat_list_entries(self, recent_only: bool = False) -> list[ChatEntry]:
        return await self._chat.chat_list_entries(recent_only)

    async def read_chat(self, chat_id: str) -> list[ChatMessage]:
        return await self._chat.read_chat(chat_id)

    async def chat_quick_replies(self) -> list[str]:
        return await self._chat.chat_quick_replies()

    async def click_quick_reply(self, label: str) -> None:
        await self._chat.click_quick_reply(label)

    async def can_send_text(self) -> bool:
        return await self._chat.can_send_text()

    async def send_chat_reply(self, text: str) -> None:
        await self._chat.send_chat_reply(text)

    async def leave_chat(self) -> None:
        await self._chat.leave_chat()

    async def leave_chat_by_id(self, chat_id: str) -> None:
        await self._chat.leave_chat_by_id(chat_id)

    async def leave_stale_chats(self, max_age_days: int) -> dict:
        return await self._chat.leave_stale_chats(max_age_days)

    async def fill_form(self, url, answer, submit: bool, cv_path=None) -> dict:
        return await self._chat.fill_form(url, answer, submit, cv_path)

    # --- вакансии (делегирование в HhListingsOps) ---
    async def open_listings(self) -> None:
        await self._listings.open_listings()

    async def read_listings(self) -> list[Listing]:
        return await self._listings.read_listings()

    async def read_listing_details(self, listing: Listing) -> str:
        return await self._listings.read_listing_details(listing)

    async def respond_to_listing(
        self, listing: Listing, text: str, answer_question: Callable[[str], str]
    ) -> None:
        await self._listings.respond_to_listing(listing, text, answer_question)
