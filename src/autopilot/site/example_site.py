"""Шаблонный адаптер сайта на основе селекторов из YAML-конфига.

Это рабочий каркас: селекторы берутся из config.yaml. Скорее всего под
реальный сайт придётся уточнить, КАК извлекать id/автора/текст — места
помечены комментарием TODO. Логика вокруг (LLM, дедуп, отправка) уже готова.
"""
from __future__ import annotations

import hashlib

from loguru import logger
from playwright.async_api import Page

from ..config import SiteConfig
from .base import ChatEntry, ChatMessage, Listing


def _stable_id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


class ExampleSiteAdapter:
    def __init__(self, page: Page, cfg: SiteConfig, on_captcha=None) -> None:
        self._page = page
        self._cfg = cfg
        self._sel = cfg.selectors

    # --- чат ---
    # Шаблонный адаптер работает с одним общим тредом чата: он и есть
    # единственный «диалог» с фиксированным id.
    async def open_chat(self) -> None:
        await self._page.goto(self._cfg.chat_url, wait_until="domcontentloaded")

    async def set_unread_filter(self, on: bool) -> None:  # noqa: D401
        pass  # шаблон: фильтра «только непрочитанные» нет

    async def chat_reply_options(self) -> list[str]:  # noqa: D401
        return []  # шаблон: кнопок быстрых ответов нет

    async def click_chat_option(self, text: str) -> bool:  # noqa: D401
        return False

    async def chat_ids(self) -> list[str]:
        return ["main"]

    async def read_chat(self, chat_id: str) -> list[ChatMessage]:
        msgs: list[ChatMessage] = []
        nodes = await self._page.locator(self._sel.chat_message).all()
        for node in nodes:
            author = (await node.locator(self._sel.chat_message_author).inner_text()).strip()
            text = (await node.locator(self._sel.chat_message_text).inner_text()).strip()
            if not text:
                continue
            msgs.append(ChatMessage(id=_stable_id(author, text), author=author, text=text))
        return msgs

    async def send_chat_reply(self, text: str) -> None:
        await self._page.fill(self._sel.chat_input, text)
        await self._page.click(self._sel.chat_send_button)
        logger.info("Отправлен ответ в чат")

    async def leave_chat(self) -> None:  # noqa: D401 — generic-адаптер не умеет выходить
        logger.info("example: leave_chat не поддержан — пропуск")

    async def chat_list_entries(self, recent_only: bool = False) -> list[ChatEntry]:  # noqa: D401
        return []

    async def visible_chat_cells(self) -> list[ChatEntry]:  # noqa: D401
        # Шаблон: список не виртуализирован — отдаём весь разом (за один шаг обхода).
        return await self.chat_list_entries(recent_only=True)

    async def scroll_chat_list(self) -> bool:  # noqa: D401
        return False  # прокрутка не нужна: весь список уже в visible_chat_cells

    async def leave_chat_by_id(self, chat_id: str) -> None:  # noqa: D401 — не поддержано
        logger.info("example: leave_chat_by_id не поддержан — пропуск")

    async def leave_stale_chats(self, max_age_days: int) -> dict:  # noqa: D401 — не поддержано
        return {"left": 0, "failed": 0}

    async def fill_form(self, url, answer, submit: bool, cv_path=None, brain=None,
                        shot_dir=None, tag: str = "form") -> dict:  # noqa: D401
        return {"status": "error", "filled": 0}

    # --- объявления ---
    async def open_listings(self) -> None:
        await self._page.goto(self._cfg.listings_url, wait_until="domcontentloaded")

    async def bump_resumes(self) -> int:
        return 0

    async def read_listings(self) -> list[Listing]:
        result: list[Listing] = []
        cards = await self._page.locator(self._sel.listing_card).all()
        for card in cards:
            title = (await card.locator(self._sel.listing_title).inner_text()).strip()
            body = (await card.locator(self._sel.listing_body).inner_text()).strip()
            href = await card.locator(self._sel.listing_link).get_attribute("href") or ""
            result.append(
                Listing(id=_stable_id(title, href), title=title, body=body, url=href)
            )
        return result

    async def read_search(self, url: str) -> list[Listing]:
        # Шаблонный адаптер: один поиск = одна страница выдачи по URL.
        await self._page.goto(url, wait_until="domcontentloaded")
        return await self.read_listings()

    async def read_listing_details(self, listing: Listing) -> str:
        # У шаблонного адаптера нет отдельной страницы вакансии — отдаём body.
        return listing.body

    async def open_response(self, listing: Listing) -> None:
        # У шаблонного адаптера нет предварительных проверок состояния страницы.
        if listing.url:
            await self._page.goto(listing.url, wait_until="domcontentloaded")

    async def submit_response(
        self, listing: Listing, text: str, answer_question=None
    ) -> None:
        # У шаблонного адаптера вопросы работодателя не поддержаны (answer_question игнор).
        await self._page.click(self._sel.listing_respond_button)
        await self._page.fill(self._sel.listing_response_input, text)
        await self._page.click(self._sel.listing_response_submit)
        logger.info("Отправлен отклик на объявление: {}", listing.title)
