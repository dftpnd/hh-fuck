"""Задача: искать вакансии, читать их и откликаться сопроводительным письмом."""
from __future__ import annotations

import asyncio
import random
from datetime import date

import numpy as np
from loguru import logger
from playwright.async_api import Error as PlaywrightError

from .. import embed
from ..answerer import QuestionAnswerer
from ..config import ListingsFilter, SearchGroup
from ..embed import Embedder
from ..llm import LlmUnavailable
from ..pause import PauseGate
from ..site.base import (
    AlreadyApplied,
    CaptchaUnsolved,
    DailyLimitReached,
    LikelyRejection,
    Listing,
    NoCoverLetterField,
    ResponseNeedsQuestions,
    ResponseUnavailable,
    SiteAdapter,
    SubmitNotFound,
)
from ..store import Store
from .guard import ActionGuard
from .shortlist import Shortlist

# Ширина «полки» близких score: вакансии в пределах этого косинуса считаем равными
# по релевантности, и внутри полки выше ставим более свежие (тай-брейк по дате).
_TIE_BUCKET = 0.01

# Столько ПОДРЯД сорвавшихся откликов (SubmitNotFound/неожиданная ошибка) прекращают
# проход: это сломанная разметка/сеть, а не вакансии. 24.07 без предохранителя бот
# за полчаса пожёг 55 лучших кандидатов об одну сменившуюся кнопку отправки.
_FAIL_STREAK_LIMIT = 3

# Столько безрезультатных заходов на ОДНУ вакансию (форма без полей / без поля письма)
# терпим, прежде чем снять её из пула. Такие исходы записи в историю не оставляют —
# без этого предела вакансия возвращалась в каждый проход (живой случай: 25 заходов
# за сутки на одну и ту же, причём переход на форму у hh сам создаёт отклик).
_MAX_VACANCY_ATTEMPTS = 3


def company_key(employer: str | None) -> str:
    """Ключ дедупа по компании: нормализованное имя (регистр/пробелы не различаем)."""
    return " ".join((employer or "").lower().split())


class ListingHunter:
    def __init__(
        self,
        adapter: SiteAdapter,
        store: Store,
        guard: ActionGuard,
        flt: ListingsFilter,
        letter: str,
        contacts: str,
        answerer: QuestionAnswerer,
        embedder: Embedder,
        profile: str,
        profile_text: str,
        min_similarity: float = 0.0,
        apply_order: str = "relevance",
        groups: list[str] | None = None,
        pause_gate: PauseGate | None = None,
    ) -> None:
        self._adapter = adapter
        self._store = store
        self._guard = guard
        self._flt = flt
        # Порог балла LLM-судьи заголовка (0-10). 0 — фильтр выключен: профиль без
        # target_role работает как раньше (см. tasks.title_fit).
        self._title_min_fit = int(getattr(flt, "title_min_fit", 0) or 0)
        # Готовое письмо профиля: статичный шаблон + дословный блок контактов под ним.
        # Собираем один раз — оно одинаково для всех вакансий (см. config.cover_letter).
        self._letter = "\n\n".join(p for p in (letter.strip(), (contacts or "").strip()) if p)
        self._answerer = answerer
        self._embedder = embedder
        # Имя профиля (аккаунт) — ключ дедупа/лимита/счётчиков откликов.
        self._profile = profile
        # Текст резюме профиля — вектор для подбора релевантных вакансий (кэш ниже).
        self._profile_text = profile_text or ""
        self._min_sim = min_similarity
        self._order = apply_order
        # Кого вообще имеет смысл рассматривать (группы профиля, обогащённость,
        # порог косинуса) — общий с судьёй заголовка отбор.
        self._shortlist = Shortlist(
            store, embedder, profile, self._profile_text,
            groups=list(groups) if groups else [],
            min_similarity=min_similarity,
        )
        self._pause = pause_gate

    @staticmethod
    def _vac_text(title: str, body: str) -> str:
        """Текст вакансии для эмбеддинга: заголовок + описание."""
        return f"{title}. {body or ''}".strip()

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

        if self._store.applied_today(self._profile) >= self._flt.daily_limit:
            logger.info("Дневной лимит откликов достигнут ({}).", self._flt.daily_limit)
            return 0

        handled = 0
        for listing in listings:
            # Мягкая пауза: если запросили — доработали предыдущую вакансию и встаём
            # ЗДЕСЬ, перед следующей (ничего не бросив на полушаге).
            if self._pause is not None:
                await self._pause.wait_if_paused()
            if handled >= self._flt.max_per_run:
                logger.info("Лимит откликов за проход ({}) — стоп.", self._flt.max_per_run)
                break
            if self._store.applied_today(self._profile) >= self._flt.daily_limit:
                logger.info("Дневной лимит ({}) — стоп.", self._flt.daily_limit)
                break
            if self._store.has_application(self._profile, listing.id):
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
                    self._profile, listing.id, listing.title, listing.url, "already", None
                )
            except ResponseNeedsQuestions as e:
                logger.warning(
                    "❓ ВАКАНСИЯ С ВОПРОСАМИ (пропускаю): {}\n   причина: {}\n   {}",
                    listing.title,
                    e,
                    listing.url,
                )
                self._store.record_application(
                    self._profile, listing.id, listing.title, listing.url, "questions", None
                )
            except LikelyRejection:
                logger.info("⚠️ hh прогнозирует отказ — пропускаю: {}", listing.title)
                self._store.record_application(
                    self._profile, listing.id, listing.title, listing.url, "skipped", None
                )
            except NoCoverLetterField:
                logger.warning(
                    "✋ Без сопроводительного не откликаюсь: {}", listing.title
                )
            except Exception:  # noqa: BLE001 — одна вакансия не должна ронять проход
                logger.exception("Ошибка на вакансии '{}' — помечаю failed", listing.title)
                self._store.record_application(
                    self._profile, listing.id, listing.title, listing.url, "failed", None
                )
            await self._pace()

        logger.info("Проход завершён. Обработано: {}. История: {}",
                    handled, self._store.stats(self._profile))
        return handled

    async def scan_group(self, group: SearchGroup) -> int:
        """Скан одной группы: собрать ВСЮ выдачу и сложить в очередь откликов.

        Кладём всё найденное (без фильтра слов; дедуп только по id внутри очереди),
        поэтому счётчик группы = размер выдачи, как на hh. Уже отработанные вакансии
        отсекает не скан, а разбор очереди (apply_from_queue пропускает те, на которые
        уже откликались). Один проход по всей пагинации, затем процесс завершается —
        кнопка скана в виджете гаснет. Возвращает число вакансий в выдаче группы.
        """
        listings = await self._adapter.read_search(group.url)
        logger.info("Скан «{}»: в выдаче {}", group.name, len(listings))
        # Считаем эмбеддинги всей выдачи одним батчем (для подбора под резюме профилей).
        vecs = self._embedder.encode([self._vac_text(l.title, l.body) for l in listings])
        for listing, vec in zip(listings, vecs):
            # Мягкая пауза: встаём на границе вакансий, ничего не бросая на полушаге.
            if self._pause is not None:
                await self._pause.wait_if_paused()
            self._store.enqueue(
                self._profile, group.name, listing.id, listing.title, listing.url,
                listing.body, embed.to_blob(vec), listing.employer,
            )
        in_queue = self._store.queue_counts(self._profile).get(group.name, 0)
        logger.info("Скан «{}» завершён: в очереди группы {} (из {} в выдаче)",
                    group.name, in_queue, len(listings))
        return len(listings)

    async def bump_resumes(self) -> int:
        """Поднять резюме в поиске — делаем на старте фазы откликов."""
        return await self._adapter.bump_resumes()

    async def apply_from_queue(self) -> int | None:
        """Один проход откликов: из пула профиля берём вакансии, наиболее подходящие
        его резюме (косинус эмбеддингов), и откликаемся лучшими сверху.

        «Уже откликался» — по этому профилю (candidates_for исключает такие). Порог
        min_similarity отсекает совсем нерелевантное; необогащённые вакансии в отклик
        не идут вовсе (см. _rank_candidates). Возвращает число обработанных за проход;
        None — пул пуст (кандидатов нет вовсе), фазе больше нечего делать.

        Предохранитель от системных сбоев: _FAIL_STREAK_LIMIT сорвавшихся ПОДРЯД
        (кнопка отправки не нашлась / неожиданная ошибка) прекращают проход — иначе
        сломанная разметка hh жжёт весь пул одним проходом.

        Одной компании — не больше одного отклика в день: работодатели клонируют
        вакансию по городам, и в порядке «по свежести» бот иначе откликался на все
        копии подряд. Пропущенные копии остаются в пуле и доступны со следующего дня.
        """
        if self._store.applied_today(self._profile) >= self._flt.daily_limit:
            logger.info("Дневной лимит откликов достигнут ({}).", self._flt.daily_limit)
            return 0
        ranked = self._rank_candidates()
        self._store.set_top(self._profile, [row[3] for row in ranked[:5]], len(ranked))
        if not ranked:
            logger.info("Нет подходящих вакансий в пуле — нечего откликать.")
            return None
        order_label = "по свежести" if self._order == "fresh" else "по релевантности"
        logger.info(
            "К отклику {}: топ {} из {} кандидатов (лучший score={:.3f})",
            order_label, min(len(ranked), self._flt.max_per_run), len(ranked), ranked[0][0],
        )

        applied_companies = {
            company_key(e) for e in self._store.employers_applied_today(self._profile)
        }
        handled = 0
        fail_streak = 0
        for score, vid, _group, title, url, body, employer in ranked:
            if self._pause is not None:
                await self._pause.wait_if_paused()
            if handled >= self._flt.max_per_run:
                logger.info("Лимит откликов за проход ({}) — стоп.", self._flt.max_per_run)
                break
            if self._store.applied_today(self._profile) >= self._flt.daily_limit:
                logger.info("Дневной лимит ({}) — стоп.", self._flt.daily_limit)
                break
            if self._store.has_application(self._profile, vid):
                continue  # уже откликнулись (в этом проходе/ранее)
            ckey = company_key(employer)
            if ckey and ckey in applied_companies:
                logger.info(
                    "🏢 «{}» уже получила отклик сегодня — пропускаю: {} (вернётся завтра)",
                    employer, title,
                )
                continue

            listing = Listing(id=vid, title=title, body=body or "", url=url)
            handled += 1
            logger.info("→ score={:.3f}: {}", score, title)
            try:
                if await self._handle_one(listing) and ckey:
                    applied_companies.add(ckey)
                fail_streak = 0
            except AlreadyApplied:
                fail_streak = 0
                logger.info("↩️ Уже откликались ранее: {}", title)
                self._store.record_application(
                    self._profile, vid, title, url, "already", None
                )
            except DailyLimitReached:
                # Глобальный стоп: суточный лимит hh исчерпан. Вакансию НЕ трогаем —
                # вернётся в проход после сброса лимита.
                logger.warning(
                    "hh: суточный лимит откликов (200/24ч) исчерпан — прекращаю проход. "
                    "«{}» остаётся в пуле.", title,
                )
                break
            except LlmUnavailable as e:
                logger.error(
                    "🧠 LLM недоступна — прекращаю проход. «{}» остаётся в пуле. "
                    "Причина: {}", title, e,
                )
                break
            except CaptchaUnsolved:
                # Сессию зафлагали и капчу не решили — следующие вакансии упрутся в ту
                # же капчу. Стоп прохода, вакансия остаётся в пуле.
                logger.warning(
                    "🔒 Капча не решена — прекращаю проход. «{}» остаётся в пуле.", title,
                )
                break
            except ResponseNeedsQuestions as e:
                fail_streak = 0
                logger.warning(
                    "❓ ВАКАНСИЯ С ВОПРОСАМИ (пропускаю): {}\n   причина: {}\n   {}",
                    title, e, url,
                )
                self._store.record_application(
                    self._profile, vid, title, url, "questions", None
                )
            except LikelyRejection:
                fail_streak = 0
                logger.info("⚠️ hh прогнозирует отказ — пропускаю: {}", title)
                self._store.record_application(
                    self._profile, vid, title, url, "skipped", None
                )
            except ResponseUnavailable:
                fail_streak = 0
                self._store.mark_unavailable(self._profile, vid)
                logger.info(
                    "🚫 hh: «{}» недоступна для отклика — помечаю снятой", title
                )
            except NoCoverLetterField:
                # Без письма не откликаемся; в историю не пишем — вакансия остаётся
                # в пуле и попадёт в следующий проход (до предела попыток).
                logger.warning(
                    "✋ Без сопроводительного не откликаюсь: «{}» остаётся в пуле.",
                    title,
                )
                self._count_fruitless(vid, title)
            except SubmitNotFound:
                # Письмо заполнено, а кнопки отправки нет — вёрстка/недогрузка,
                # НЕ вина вакансии: не записываем, остаётся в пуле (до предела попыток).
                self._count_fruitless(vid, title)
                fail_streak += 1
                if fail_streak >= _FAIL_STREAK_LIMIT:
                    logger.error(
                        "⛔ {} откликов подряд без кнопки отправки — похоже, hh сменил "
                        "разметку. Прекращаю проход, пул не трогаю (см. дамп кнопок выше).",
                        fail_streak,
                    )
                    break
            except PlaywrightError as e:
                # Браузер/страница закрыты (остановка процесса) — НЕ вина вакансии:
                # не помечаем failed, оставляем в пуле для повтора.
                if "has been closed" in str(e):
                    logger.warning(
                        "Отклик прерван — браузер закрыт (остановка). «{}» остаётся в "
                        "пуле, прекращаю проход.", title,
                    )
                    break
                logger.exception("Ошибка на вакансии '{}' — помечаю failed", title)
                self._store.record_application(
                    self._profile, vid, title, url, "failed", None
                )
                fail_streak += 1
                if fail_streak >= _FAIL_STREAK_LIMIT:
                    logger.error(
                        "⛔ {} сбоев подряд — это системная поломка, а не вакансии. "
                        "Прекращаю проход, чтобы не жечь пул.", fail_streak,
                    )
                    break
            except Exception:  # noqa: BLE001 — одна вакансия не должна ронять проход
                logger.exception("Ошибка на вакансии '{}' — помечаю failed", title)
                self._store.record_application(
                    self._profile, vid, title, url, "failed", None
                )
                fail_streak += 1
                if fail_streak >= _FAIL_STREAK_LIMIT:
                    logger.error(
                        "⛔ {} сбоев подряд — это системная поломка, а не вакансии. "
                        "Прекращаю проход, чтобы не жечь пул.", fail_streak,
                    )
                    break
            # Паузы между откликами нет: после отправки сразу берём следующую.
        else:
            # Прошли ВЕСЬ ранжированный список без транзиентного break (лимит/капча/LLM).
            # Ничего не обработали → все кандидаты заблокированы на сегодня (company-dedup
            # «вернётся завтра» / уже отработаны). Ждать 900с и перепроверять бессмысленно —
            # сообщаем «пул исчерпан» (None), фаза завершается и ход идёт дальше.
            if handled == 0:
                logger.info(
                    "Все кандидаты пула отработаны/заблокированы на сегодня — "
                    "завершаю фазу откликов."
                )
                return None

        logger.info("Проход откликов завершён. Обработано: {}. История профиля: {}",
                    handled, self._store.stats(self._profile))
        return handled

    def _count_fruitless(self, vid: str, title: str) -> None:
        """Заход кончился ничем (записи в историю нет) — считаем попытки.

        Дошли до предела — снимаем вакансию из пула: раз за разом открывать её
        форму бессмысленно и вредно (переход по response_url у hh создаёт отклик)."""
        attempts = self._store.bump_attempt(self._profile, vid)
        if attempts >= _MAX_VACANCY_ATTEMPTS:
            self._store.mark_unavailable(self._profile, vid)
            logger.warning(
                "🚫 «{}»: {} захода подряд без результата — снимаю из пула.",
                title, attempts,
            )

    @staticmethod
    def _freshness(published: str | None) -> float:
        """Свежесть для тай-брейка: больше = свежее. Нет/битая дата → 0 (самая старая)."""
        if not published:
            return 0.0
        try:
            y, m, d = (int(x) for x in published.split("-"))
            return float(date(y, m, d).toordinal())
        except (ValueError, TypeError):
            return 0.0

    def _drop_by_title_fit(self, picked: list[tuple]) -> list[tuple]:
        """Отсев по баллу судьи заголовка (r[9]); NULL — «не судили», тоже мимо.

        Fail-closed сознательно: вердикта нет — молчим, а не откликаемся вслепую.
        Молчаливое падение обратно на «эмбеддинг решит сам» вернуло бы ровно тот
        случай, ради которого судья и заведён (фулстак на «Senior Go разработчик»).
        Неосуждённые лечатся проходом судейства (`autopilot run --judge`).
        """
        low = sum(1 for _s, r in picked if r[9] is not None and r[9] < self._title_min_fit)
        if low:
            logger.info(
                "Заголовок не по профилю (пропускаю): {} вакансий из шортлиста "
                "(порог fit≥{}).", low, self._title_min_fit,
            )
        unjudged = sum(1 for _s, r in picked if r[9] is None)
        self._store.set_unjudged_shortlist(self._profile, unjudged)
        if unjudged:
            logger.warning(
                "⚠️ {} вакансий без вердикта по заголовку — на них не откликаюсь, "
                "нужен проход судейства: autopilot run --judge", unjudged,
            )
        return [
            (s, r) for s, r in picked
            if r[9] is not None and r[9] >= self._title_min_fit
        ]

    def _rank_candidates(self) -> list[tuple]:
        """Кандидаты шортлиста, отсортированные по релевантности резюме (убыв.).

        Строки: (score, vacancy_id, group_name, title, url, body, employer).
        Кого рассматривать вообще — решает Shortlist (группы профиля, стоп-слова
        заголовка, обогащённость, порог min_similarity); здесь остаётся отсев по
        вердикту судьи заголовка и порядок. При БЛИЗКИХ score (в пределах одной
        «полки» _TIE_BUCKET) выше ставим более свежие по дате публикации.
        """
        picked = self._shortlist.candidates()
        if self._title_min_fit > 0:
            picked = self._drop_by_title_fit(picked)
        if not picked:
            return []
        # r[6] — published_at, r[7] — employer (могут быть None у старых строк).
        # Свежесть кладём последним полем и используем только для сортировки.
        ranked = [
            (score, r[0], r[1], r[2], r[3], r[4], r[7] or "", self._freshness(r[6]))
            for score, r in picked
        ]
        if self._order == "fresh":
            # Сначала самые свежие по дате публикации, score — вторичный тай-брейк.
            ranked.sort(key=lambda t: (t[7], round(t[0] / _TIE_BUCKET)), reverse=True)
        else:
            # Основной ключ — «полка» score (округление до _TIE_BUCKET), вторичный — свежесть.
            ranked.sort(key=lambda t: (round(t[0] / _TIE_BUCKET), t[7]), reverse=True)
        return [t[:7] for t in ranked]

    async def _handle_one(self, listing: Listing) -> bool:
        # Шаги пишем в INFO (не DEBUG): между ними по 10-60с браузера и LLM, и без
        # этих строк в статусе виджета висит прошлая вакансия — выглядит как зависон.
        # Открываем вакансию в новой вкладке: полное описание + проверки состояния
        # («уже откликались», прогноз отказа) — они вылетают отсюда, со страницы
        # вакансии, потому что открытие формы отклика у hh УЖЕ создаёт отклик.
        logger.info("📄 Открываю вакансию: {}", listing.title)
        details = await self._adapter.read_listing_details(listing)
        jd = details or listing.body

        # Откликаемся на всё, что прошло поиск (URL) и ключевые слова — без
        # LLM-оценки релевантности. Отсев мусора — через exclude_keywords.

        # Письмо статичное (шаблон профиля + контакты) — LLM тут не участвует.
        letter = self._letter
        approved = await self._guard.allow(
            kind="отклик на объявление", context=listing.title, proposed=letter
        )
        if not approved:
            return False  # dry-run или отклонено — не отправляем, из очереди не убираем

        # Точка невозврата: сам переход на форму hh засчитывает как отклик. Идём сюда
        # только с готовым письмом — иначе работодатель получит пустой отклик.
        logger.info("📝 Открываю форму отклика: {}", listing.title)
        await self._adapter.open_response(listing)

        # callback для вопросов работодателя: свободный текст -> короткий ответ,
        # варианты -> выбор одного из них. Контекст — описание вакансии.
        def answer_question(question: str, options: list[str]) -> str:
            if options:
                return self._answerer.choose(question, options, jd)
            return self._answerer.answer(question, jd)

        logger.info("📨 Отправляю отклик: {}", listing.title)
        await self._adapter.submit_response(listing, letter, answer_question)
        self._store.record_application(
            self._profile, listing.id, listing.title, listing.url, "applied", letter
        )
        self._store.log_event(self._profile, "applied")
        logger.info("✅ Откликнулся: {} — {}", listing.title, listing.url)
        return True

    async def _pace(self) -> None:
        """Человеческая пауза между вакансиями (анти-детект/анти-спам)."""
        hi = self._flt.pace_max_seconds
        if hi <= 0:
            return
        delay = random.uniform(self._flt.pace_min_seconds, hi)
        # INFO (не DEBUG): чтобы пауза была видна в статусе виджета — иначе висит
        # старое «✅ Откликнулся…» и кажется, что процесс завис.
        logger.info("⏳ Пауза {:.0f}с перед следующей вакансией (анти-бот)", delay)
        await asyncio.sleep(delay)
