"""Адаптер hh.ru (HeadHunter) — фасад (GRASP Pure Fabrication) над двумя когезивными
наборами операций: чат (HhChatOps) и вакансии (HhListingsOps).

Реализует протокол SiteAdapter, делегируя вызовы соответствующему сотруднику. Оба
работают в одном окне браузера: фазы чата и откликов запускаются по отдельности
(вручную), поэтому окно не делится. Селекторы hh (data-qa) и хелперы — в hh_selectors.
"""
from __future__ import annotations

from typing import Awaitable, Callable

from playwright.async_api import Page

from ..config import SiteConfig
from .base import ChatEntry, ChatMessage, Listing
from .hh_chat import HhChatOps
from .hh_listings import HhListingsOps


class HhAdapter:
    def __init__(
        self,
        page: Page,
        cfg: SiteConfig,
        on_captcha: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._chat = HhChatOps(page, cfg)
        self._listings = HhListingsOps(page, cfg, on_captcha=on_captcha)

    # --- чат (делегирование в HhChatOps) ---
    async def open_chat(self) -> None:
        await self._chat.open_chat()

    async def set_unread_filter(self, on: bool) -> None:
        await self._chat.set_unread_filter(on)

    async def chat_ids(self) -> list[str]:
        return await self._chat.chat_ids()

    async def chat_list_entries(self, recent_only: bool = False) -> list[ChatEntry]:
        return await self._chat.chat_list_entries(recent_only)

    async def visible_chat_cells(self) -> list[ChatEntry]:
        return await self._chat.visible_chat_cells()

    async def scroll_chat_list(self) -> bool:
        return await self._chat.scroll_chat_list()

    async def read_chat(self, chat_id: str) -> list[ChatMessage]:
        return await self._chat.read_chat(chat_id)

    async def can_send_text(self) -> bool:
        return await self._chat.can_send_text()

    async def send_chat_reply(self, text: str) -> None:
        await self._chat.send_chat_reply(text)

    async def chat_reply_options(self) -> list[str]:
        return await self._chat.chat_reply_options()

    async def click_chat_option(self, text: str) -> bool:
        return await self._chat.click_chat_option(text)

    async def leave_chat(self) -> None:
        await self._chat.leave_chat()

    async def leave_chat_by_id(self, chat_id: str) -> None:
        await self._chat.leave_chat_by_id(chat_id)

    async def leave_stale_chats(self, max_age_days: int) -> dict:
        return await self._chat.leave_stale_chats(max_age_days)

    async def fill_form(self, url, answer, submit: bool, cv_path=None, brain=None,
                        shot_dir=None, tag: str = "form") -> dict:
        return await self._chat.fill_form(
            url, answer, submit, cv_path, brain=brain, shot_dir=shot_dir, tag=tag
        )

    # --- вакансии (делегирование в HhListingsOps) ---
    async def open_listings(self) -> None:
        await self._listings.open_listings()

    async def bump_resumes(self) -> int:
        return await self._listings.bump_resumes()

    async def read_listings(self) -> list[Listing]:
        return await self._listings.read_listings()

    async def read_search(self, url: str) -> list[Listing]:
        return await self._listings.read_search(url)

    async def read_listing_details(self, listing: Listing) -> str:
        return await self._listings.read_listing_details(listing)

    async def open_response(self, listing: Listing) -> None:
        await self._listings.open_response(listing)

    async def submit_response(
        self, listing: Listing, text: str, answer_question: Callable[[str], str]
    ) -> None:
        await self._listings.submit_response(listing, text, answer_question)
