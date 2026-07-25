"""Операции с вакансиями hh (SRP: выдача, чтение вакансии, отклик).

Работает в главном окне (окно поиска). Отклик — цепочка: прямой URL формы →
проверка «уже откликались» → сопроводительное → вопросы работодателя → submit.
"""
from __future__ import annotations

import asyncio
import random
from typing import Awaitable, Callable

from loguru import logger
from playwright.async_api import Page, TimeoutError as PWTimeout

from ..config import SiteConfig
from .base import (
    AlreadyApplied,
    CaptchaUnsolved,
    DailyLimitReached,
    LikelyRejection,
    Listing,
    NoCoverLetterField,
    ResponseNeedsQuestions,
    ResponseUnavailable,
    SubmitNotFound,
)
from .hh_captcha import is_captcha, wait_out_captcha
from .hh_selectors import Sel, match_option, vacancy_id

# Только формы с «вы/вас/ваш»: голое «уже отклик…» матчится на счётчик hh
# «уже откликнулись N человек» (страница вакансии, куда hh редиректит например
# при предупреждении о другой стране) и давало ложные already.
RESPONDED_PATTERN = (
    "вы откликнулись|вы уже отклика|ваш отклик"
    "|вас пригласили|вам отказали|смотреть отклик"
)


class HhListingsOps:
    def __init__(
        self,
        main_page: Page,
        cfg: SiteConfig,
        on_captcha: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._page = main_page
        self._cfg = cfg
        self._on_captcha = on_captcha

    async def open_listings(self) -> None:
        await self._page.goto(self._cfg.listings_url, wait_until="domcontentloaded")

    async def read_listings(self) -> list[Listing]:
        """Собирает вакансии по ВСЕМ настроенным поискам (разные роли), дедуп по id."""
        groups = self._cfg.groups()
        result: list[Listing] = []
        seen: set[str] = set()
        for g in groups:
            await self._read_search(g.url, result, seen, self._cfg.max_pages)
        logger.debug("hh: собрано вакансий: {} (поисков: {})", len(result), len(groups))
        return result

    async def read_search(self, url: str) -> list[Listing]:
        """Вакансии ОДНОГО поиска (группы) — для скана: идём до конца выдачи
        (потолок scan_max_pages), дедуп внутри поиска."""
        result: list[Listing] = []
        seen: set[str] = set()
        await self._read_search(url, result, seen, self._cfg.scan_max_pages)
        return result

    async def _read_search(
        self, base_url: str, result: list[Listing], seen: set[str], max_pages: int
    ) -> None:
        """Пройти пагинацию одного поиска (hh отдаёт ~20/стр.), добавляя новые в result.

        Останавливается на пустой странице или странице без новых (конец выдачи), но
        не позже max_pages — предохранитель."""
        for p in range(max(1, max_pages)):
            await self._page.goto(self._page_url(base_url, p), wait_until="domcontentloaded")
            # Ждём, пока SERP дорисует карточки (hh подгружает их JS после
            # domcontentloaded), иначе locator().all() вернёт пусто и проход оборвётся.
            try:
                await self._page.locator(Sel.card).first.wait_for(
                    state="attached", timeout=15000
                )
            except PWTimeout:
                return  # карточек нет и через 15с — выдача закончилась
            cards = await self._page.locator(Sel.card).all()
            if not cards:
                return
            new_on_page = 0
            for card in cards:
                listing = await self._extract_card(card)
                if listing is None or listing.id in seen:
                    continue
                seen.add(listing.id)
                result.append(listing)
                new_on_page += 1
            if new_on_page == 0:
                return  # только дубли — дальше смысла нет
            await self._page.wait_for_timeout(random.randint(200, 600))  # пауза перелистывания

    def _page_url(self, base_url: str, page_index: int) -> str:
        sep = "&" if "?" in base_url else "?"
        return f"{base_url}{sep}page={page_index}"

    async def _extract_card(self, card) -> Listing | None:
        title_link = card.locator(Sel.card_title).first
        try:
            title = (await title_link.inner_text()).strip()
            href = (await title_link.get_attribute("href")) or ""
        except PWTimeout:
            return None  # карточка без ссылки (реклама и т.п.)
        if not href:
            return None
        body = await self._card_summary(card, title)
        employer = await self._card_employer(card)
        return Listing(
            id=vacancy_id(href), title=title, body=body, url=href, employer=employer
        )

    async def _card_employer(self, card) -> str:
        """Имя компании с карточки; пусто, если блока нет (анонимная вакансия и т.п.)."""
        emp = card.locator(Sel.card_employer).first
        try:
            if await emp.count() == 0:
                return ""
            return (await emp.inner_text()).strip()
        except PWTimeout:
            return ""

    async def _card_summary(self, card, title: str) -> str:
        """Компактное описание из видимого текста карточки (полного текста на выдаче нет)."""
        try:
            raw = await card.inner_text()
        except PWTimeout:
            return ""
        skip = {title, "Откликнуться", "Показать контакты", "Смотреть контакты"}
        lines = (ln.strip() for ln in raw.splitlines())
        parts = [ln for ln in lines if ln and ln not in skip]
        return " · ".join(dict.fromkeys(parts))  # dedupe, сохраняя порядок

    async def read_listing_details(self, listing: Listing) -> str:
        """Открывает вакансию в НОВОЙ вкладке, читает полное описание, закрывает.

        Путь ОТКЛИКА: браузер уже открыт, читаем JD для письма. Обогащение пула
        (enrich) браузер не использует — там HTTP (см. site.hh_fetch)."""
        if not listing.url:
            return ""
        # Фокусируем окно поиска, чтобы вкладка открылась в нём, а не в окне чата.
        await self._page.bring_to_front()
        page = await self._page.context.new_page()
        try:
            await page.goto(listing.url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(random.randint(300, 900))  # короткое «время на чтение»
            # Капча вместо вакансии: без ожидания это выглядело как «описание не найдено»
            # и письмо писалось бы вслепую, по одному заголовку.
            if is_captcha(page.url) and not await wait_out_captcha(
                page, self._on_captcha, "чтение вакансии"
            ):
                return ""
            desc = page.locator(Sel.vacancy_description).first
            if await desc.count() == 0:
                logger.warning("hh: описание не найдено для '{}'", listing.title)
                return ""
            return (await desc.inner_text()).strip()
        except PWTimeout:
            logger.warning("hh: не удалось открыть вакансию '{}'", listing.title)
            return ""
        finally:
            await page.close()

    async def open_response(self, listing: Listing) -> None:
        """Открыть форму отклика и проверить состояние страницы ДО генерации письма:
        капча/недоступна/лимит/уже откликались/прогноз отказа/вопросы работодателя.
        Все «не откликаемся»-исходы вылетают отсюда — LLM ещё не тратился."""
        vid = listing.id if listing.id.isdigit() else vacancy_id(listing.url)
        await self._page.goto(
            Sel.response_url.format(vid=vid), wait_until="domcontentloaded"
        )
        await self._page.wait_for_timeout(600)

        # Зафлаганную сессию hh уводит на `/account/captcha?backurl=…` вместо формы.
        # Полей там нет, и без этой проверки капча выглядела как «не нашлось поле
        # сопроводительного»: вакансия молча уходила в пропуск, а мы — на следующую,
        # где та же капча. Ждём, пока решат руками (TG-пинг), и возвращаемся на форму.
        if is_captcha(self._page.url):
            if not await wait_out_captcha(self._page, self._on_captcha, "отклики"):
                raise CaptchaUnsolved(listing.title)
            await self._page.goto(
                Sel.response_url.format(vid=vid), wait_until="domcontentloaded"
            )
            await self._page.wait_for_timeout(600)

        if self._response_unavailable():
            logger.info(
                "hh: '{}' — forceQuickResponse (недоступна для отклика)", listing.title
            )
            raise ResponseUnavailable(listing.title)

        # hh исчерпал суточный лимит (200/24ч) — вместо формы страница-заглушка.
        # Это глобальный стоп, а не проблема вакансии: прекращаем проход, вакансию
        # НЕ трогаем (останется в очереди до сброса лимита).
        if await self._daily_limit_reached():
            logger.warning("hh: суточный лимит откликов исчерпан (200/24ч)")
            raise DailyLimitReached(listing.title)

        # Уже откликались (нет в нашей БД) — hh не покажет форму → мягкий пропуск.
        # Плашка и форма рендерятся клиентским JS с задержкой: одиночная проверка
        # гонялась с рендером и пропускала плашку (25.07 — повторные письма-черновики),
        # поэтому ждём, что появится ЛИБО плашка, ЛИБО признак формы.
        await self._wait_already_or_form(listing)

        # hh сам прогнозирует отказ («Скорее всего, будет отказ») — не тратим отклик.
        if await self._likely_rejection():
            logger.info("hh: hh прогнозирует отказ на '{}' — пропускаю", listing.title)
            raise LikelyRejection(listing.title)

        # Вопросы работодателя вакансию НЕ пропускают: их заполняет submit_response
        # (_fill_questions), а решает штатный submit-гейт — обязательный без ответа
        # оставит кнопку неактивной и отклик мягко пропустится.

    async def _wait_already_or_form(self, listing: Listing) -> None:
        """До ~5с опрашиваем страницу — что появится раньше:

        * признак состоявшегося отклика → AlreadyApplied. Два маркера: текстовая
          плашка («вы откликнулись»/«пригласили»/«отказали») и DOM-кнопка чата по
          отклику (open-vacancy-chat) — она надёжнее текста и ловит состояния с
          неизвестной формулировкой плашки;
        * признак формы (кнопка отправки/поле письма/вопросы) → продолжаем отклик;
        * модалка «вакансия в другой стране» → жмём «Все равно откликнуться» и
          ждём форму дальше (hh редиректит на страницу вакансии с предупреждением,
          отклик открывается только после подтверждения).

        Ничего не появилось за весь таймаут — страница в неизвестном состоянии:
        НЕ тратим LLM и не заполняем вслепую — мягкий пропуск (SubmitNotFound),
        вакансия остаётся в пуле, серия таких подряд прекращает проход."""
        for _ in range(10):
            already = await self._page_says_responded() or (
                await self._page.locator(Sel.response_chat_link).count() > 0
            )
            if already:
                logger.info("hh: на '{}' уже был отклик — пропускаю", listing.title)
                raise AlreadyApplied(listing.title)
            if await self._page.locator(Sel.relocation_confirm).count() > 0:
                logger.info(
                    "hh: '{}' в другой стране — подтверждаю «Все равно откликнуться»",
                    listing.title,
                )
                await self._page.locator(Sel.relocation_confirm).first.click()
                await self._page.wait_for_timeout(500)
                continue
            for sel in (Sel.letter_submit, Sel.letter_toggle, Sel.task_block):
                if await self._page.locator(sel).count() > 0:
                    return
            await self._page.wait_for_timeout(500)
        logger.warning(
            "hh: на форме '{}' не появились ни плашка, ни поля — пропускаю без "
            "отклика. Кнопки на странице: {}", listing.title, await self._dump_buttons(),
        )
        raise SubmitNotFound(listing.title)

    async def submit_response(
        self, listing: Listing, text: str,
        answer_question: Callable[[str, list[str]], str],
    ) -> None:
        """Заполнить и отправить отклик на УЖЕ открытой open_response форме: письмо +
        вопросы работодателя (если есть). Обязательный неотвеченный вопрос оставит
        кнопку неактивной — тогда submit-гейт ниже мягко пропустит вакансию."""
        # Возможная модалка «другой регион/резюме» — подтверждаем.
        await self._click_if_present(Sel.relocation_confirm, timeout=2000)
        await self._fill_letter_or_raise(listing, text)
        await self._fill_questions(listing, answer_question)

        submit = self._page.locator(Sel.letter_submit).first
        try:
            await submit.wait_for(state="visible", timeout=5000)
        except PWTimeout:
            logger.warning(
                "hh: кнопка отправки не появилась для '{}' — отклик НЕ отправлен. "
                "Кнопки на странице: {}", listing.title, await self._dump_buttons(),
            )
            raise SubmitNotFound(listing.title) from None
        # Даём кнопке до ~3с включиться (валидация асинхронная). Не активна — пропускаем.
        for _ in range(6):
            if await submit.is_enabled():
                break
            await self._page.wait_for_timeout(500)
        else:
            raise ResponseNeedsQuestions(listing.title)

        await submit.click()
        logger.info("hh: отправлен отклик на '{}'", listing.title)

    async def _fill_letter_or_raise(self, listing: Listing, text: str) -> None:
        """Раскрыть и заполнить поле сопроводительного. БЕЗ письма отклик не уходит:
        не нашли поле (сменилась вёрстка, страница не догрузилась) — одна перезагрузка
        страницы, затем NoCoverLetterField с дампом textarea в лог (для починки селектора).
        """
        for attempt in (1, 2):
            await self._click_if_present(Sel.letter_toggle, timeout=3000)
            letter = self._page.locator(Sel.letter_input).first
            try:
                await letter.wait_for(state="visible", timeout=5000)
                await letter.fill(text)
                return
            except PWTimeout:
                if attempt == 1:
                    logger.info(
                        "hh: поле сопроводительного не появилось для '{}' — "
                        "перезагружаю страницу", listing.title,
                    )
                    await self._page.reload(wait_until="domcontentloaded")
                    await self._page.wait_for_timeout(600)
        logger.warning(
            "hh: поле сопроводительного так и не нашлось для '{}' — отклик НЕ отправлен. "
            "textarea на странице: {}", listing.title, await self._dump_textareas(),
        )
        raise NoCoverLetterField(listing.title)

    async def _dump_textareas(self) -> str:
        """data-qa/name всех textarea страницы — диагностика для обновления селектора."""
        try:
            return await self._page.evaluate(
                "()=>[...document.querySelectorAll('textarea')].map(t=>"
                "`${t.dataset.qa||''}|name=${t.name||''}|visible="
                "${!!(t.offsetWidth||t.offsetHeight)}`).join('; ') || 'нет ни одной'"
            )
        except Exception:  # noqa: BLE001
            return "не удалось прочитать"

    async def _dump_buttons(self) -> str:
        """data-qa видимых кнопок страницы — диагностика для обновления селектора submit."""
        try:
            return await self._page.evaluate(
                "()=>[...document.querySelectorAll('button,[role=button]')]"
                ".filter(b=>b.offsetWidth||b.offsetHeight)"
                ".map(b=>`${b.dataset.qa||''}|${(b.innerText||'').trim().slice(0,30)}`)"
                ".join('; ') || 'нет ни одной'"
            )
        except Exception:  # noqa: BLE001
            return "не удалось прочитать"

    async def _page_says_responded(self) -> bool:
        """Текстовая плашка «мы уже откликались» (включая ответ работодателя:
        «Вас пригласили» / «Вам отказали» — это тоже состоявшийся отклик)."""
        try:
            return await self._page.evaluate(
                f"()=>/{RESPONDED_PATTERN}/i.test(document.body.innerText||'')"
            )
        except Exception:  # noqa: BLE001
            return False

    async def _likely_rejection(self) -> bool:
        """hh показал на странице отклика прогноз отказа («Скорее всего, будет отказ»)
        — по любой причине (уровень языка, опыт и т.п.). Тогда отклик не отправляем."""
        try:
            return await self._page.evaluate(
                r"()=>/скорее всего.{0,20}отказ/i.test(document.body.innerText||'')"
            )
        except Exception:  # noqa: BLE001
            return False

    async def _daily_limit_reached(self) -> bool:
        """hh показал заглушку об исчерпании суточного лимита откликов (200/24ч)."""
        try:
            return await self._page.evaluate(
                r"()=>/исчерпали лимит откликов|не более \d+ откликов/i"
                r".test(document.body.innerText||'')"
            )
        except Exception:  # noqa: BLE001
            return False

    def _response_unavailable(self) -> bool:
        return "forceQuickResponse" in self._page.url

    async def _fill_questions(
        self, listing: Listing, answer_question: Callable[[str, list[str]], str]
    ) -> None:
        blocks = self._page.locator(Sel.task_block)
        n = await blocks.count()
        if n == 0:
            return
        logger.info("hh: вопросов работодателя на '{}': {}", listing.title, n)
        # Фаза 1 — читаем все вопросы из DOM (быстро). Фаза 2 — ответы LLM для всех
        # вопросов КОНКУРЕНТНО (на форме с несколькими вопросами это одна задержка
        # вместо N последовательных). Фаза 3 — заполняем DOM.
        specs = []
        for i in range(n):
            block = blocks.nth(i)
            question = await self._question_text(block)
            options = block.locator(Sel.task_option)
            m = await options.count()
            texts = [(await options.nth(j).inner_text()).strip() for j in range(m)]
            specs.append((block, question, texts))

        answers = await asyncio.gather(
            *(asyncio.to_thread(answer_question, q, texts) for _b, q, texts in specs)
        )

        # Нерешённые вопросы НЕ рвут отклик сразу: заполняем всё, что можем, а решает
        # штатный submit-гейт. Если пропущенный вопрос необязателен — hh даст отправить;
        # если обязателен — кнопка не активируется и submit_response бросит
        # ResponseNeedsQuestions. Так один странный (часто необязательный) вопрос не
        # выбрасывает целую подходящую вакансию.
        unresolved: list[str] = []
        for (block, question, texts), chosen in zip(specs, answers):
            options = block.locator(Sel.task_option)

            # 1) выбор варианта (радио) — приоритетнее: рядом бывает скрытая textarea «другое».
            if texts:
                idx = match_option(chosen, texts)
                if idx < 0:
                    logger.warning(
                        "hh: [пропуск] не сопоставил вариант для «{}» (LLM: «{}»)",
                        question[:55], chosen[:40],
                    )
                    unresolved.append(question[:60])
                    continue
                await options.nth(idx).click()
                logger.info("hh: [выбор] «{}» -> «{}»", question[:55], texts[idx][:60])
                continue

            # 2) свободный текст (видимая textarea)
            textarea = block.locator("textarea").first
            if await textarea.count() > 0 and await textarea.is_visible():
                await textarea.fill(chosen)
                logger.info("hh: [текст] «{}» -> «{}»", question[:55], chosen[:80])
                continue

            logger.warning("hh: [пропуск] неизвестный тип вопроса «{}»", question[:55])
            unresolved.append(question[:60])

        if unresolved:
            logger.warning(
                "hh: не ответил на {}/{} вопрос(ов) в '{}': {}",
                len(unresolved), n, listing.title, "; ".join(unresolved),
            )

    async def _question_text(self, block) -> str:
        tq = block.locator(Sel.task_question).first
        if await tq.count():
            return (await tq.inner_text()).strip()
        raw = (await block.inner_text()).strip()
        return raw.replace("Писать тут", "").strip()

    async def _click_if_present(self, selector: str, timeout: int) -> None:
        loc = self._page.locator(selector).first
        try:
            await loc.wait_for(state="visible", timeout=timeout)
            await loc.click()
        except PWTimeout:
            return
