"""Задача: искать вакансии, читать их и откликаться сопроводительным письмом."""
from __future__ import annotations

import asyncio
import random

from loguru import logger

from ..answerer import QuestionAnswerer
from ..config import ListingsFilter, Prompts
from ..llm import QwenBrain
from ..reviewer import LetterReviewer
from ..site.base import AlreadyApplied, Listing, ResponseNeedsQuestions, SiteAdapter
from ..store import Store
from .guard import ActionGuard


class ListingHunter:
    def __init__(
        self,
        adapter: SiteAdapter,
        brain: QwenBrain,
        store: Store,
        guard: ActionGuard,
        prompts: Prompts,
        flt: ListingsFilter,
        reviewer: LetterReviewer,
        answerer: QuestionAnswerer,
    ) -> None:
        self._adapter = adapter
        self._brain = brain
        self._store = store
        self._guard = guard
        self._prompts = prompts
        self._flt = flt
        self._reviewer = reviewer
        self._answerer = answerer

    def _keyword_ok(self, listing: Listing) -> bool:
        text = f"{listing.title} {listing.body}".lower()
        if self._flt.exclude_keywords and any(
            k.lower() in text for k in self._flt.exclude_keywords
        ):
            return False
        if self._flt.include_keywords:
            return any(k.lower() in text for k in self._flt.include_keywords)
        return True

    async def run_once(self) -> int:
        """Один проход по выдаче: до max_per_run откликов. Возвращает число откликов."""
        await self._adapter.open_listings()
        listings = await self._adapter.read_listings()
        logger.info("Вакансий в выдаче: {}", len(listings))

        if self._store.applied_today() >= self._flt.daily_limit:
            logger.info("Дневной лимит откликов достигнут ({}).", self._flt.daily_limit)
            return 0

        handled = 0
        for listing in listings:
            if handled >= self._flt.max_per_run:
                logger.info("Лимит откликов за проход ({}) — стоп.", self._flt.max_per_run)
                break
            if self._store.applied_today() >= self._flt.daily_limit:
                logger.info("Дневной лимит ({}) — стоп.", self._flt.daily_limit)
                break
            if self._store.has_application(listing.id):
                continue  # уже откликались/обрабатывали
            if not self._keyword_ok(listing):
                continue  # не подходит по ключевым словам — дешёвый пропуск

            handled += 1
            try:
                await self._handle_one(listing)
            except AlreadyApplied:
                # уже откликались (раньше/вручную) — фиксируем 'already' (дедупится
                # has_application, но НЕ в счётчик applied-today) и не открываем больше.
                logger.info("↩️ Уже откликались ранее: {}", listing.title)
                self._store.record_application(
                    listing.id, listing.title, listing.url, "already", None
                )
            except ResponseNeedsQuestions:
                logger.warning(
                    "❓ ВАКАНСИЯ С ВОПРОСАМИ (пока пропускаю): {}\n   {}",
                    listing.title,
                    listing.url,
                )
                self._store.record_application(
                    listing.id, listing.title, listing.url, "questions", None
                )
            except Exception:  # noqa: BLE001 — одна вакансия не должна ронять проход
                logger.exception("Ошибка на вакансии '{}' — помечаю failed", listing.title)
                self._store.record_application(
                    listing.id, listing.title, listing.url, "failed", None
                )
            await self._pace()

        logger.info("Проход завершён. Обработано: {}. История: {}", handled, self._store.stats())
        return handled

    async def _handle_one(self, listing: Listing) -> None:
        # Открываем вакансию в новой вкладке и читаем полное описание.
        details = await self._adapter.read_listing_details(listing)
        jd = details or listing.body

        # LLM-оценка релевантности (если включена в конфиге).
        if self._flt.check_relevance:
            verdict = self._brain.complete_json(
                system=self._prompts.listing_relevance,
                user=f"Заголовок: {listing.title}\nОписание:\n{jd}",
            )
            if not verdict.get("relevant"):
                logger.info("Пропуск '{}': {}", listing.title, verdict.get("reason", "—"))
                return

        # Черновик письма ПОД полное описание вакансии.
        draft = self._brain.complete(
            system=self._prompts.listing_system,
            user=(
                f"Вакансия: {listing.title}\n\n"
                f"Описание вакансии:\n{jd}\n\n"
                "Напиши сопроводительное письмо под эту вакансию."
            ),
        )
        # Второй проход: ревьюер ужимает до пары предложений в живом стиле и
        # дописывает контакты.
        letter = self._reviewer.refine(draft, listing.title)
        approved = await self._guard.allow(
            kind="отклик на объявление", context=listing.title, proposed=letter
        )
        if not approved:
            return  # dry-run или отклонено — ничего не отправляем и не записываем

        # callback для вопросов работодателя: свободный текст -> короткий ответ,
        # варианты -> выбор одного из них. Контекст — описание вакансии.
        def answer_question(question: str, options: list[str]) -> str:
            if options:
                return self._answerer.choose(question, options, jd)
            return self._answerer.answer(question, jd)

        await self._adapter.respond_to_listing(listing, letter, answer_question)
        self._store.record_application(
            listing.id, listing.title, listing.url, "applied", letter
        )
        logger.info("✅ Откликнулся: {} — {}", listing.title, listing.url)

    async def _pace(self) -> None:
        """Человеческая пауза между вакансиями (анти-детект/анти-спам)."""
        hi = self._flt.pace_max_seconds
        if hi <= 0:
            return
        delay = random.uniform(self._flt.pace_min_seconds, hi)
        logger.debug("Пауза {:.0f}с перед следующей вакансией", delay)
        await asyncio.sleep(delay)
