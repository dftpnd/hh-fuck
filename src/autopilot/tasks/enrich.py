"""Обогащение пула: по необогащённым вакансиям тянем полное описание и дату публикации,
пересчитываем вектор от полного текста и сохраняем в пул (enriched=1).

Способ добычи HTML вынесен во fetcher (см. site.hh_fetch): страница вакансии hh теперь
за DDoS-Guard и голым GET не отдаётся, поэтому ходим через persistent-браузер той же
сессией, что scan/apply (см. BrowserFetcher). Это тот же вектор, что потом решает подбор
под резюме в apply_from_queue, только теперь считается от ПОЛНОГО описания, а не карточки.

Здесь же живёт judge_titles() — вердикты LLM-судьи по ЗАГОЛОВКУ (tasks.title_fit)
для шортлиста профиля. Отдельным шагом ПОСЛЕ обогащения, а не внутри него: у
необогащённой вакансии вектор считан от карточки выдачи, поэтому её место в
шортлисте ещё неизвестно, и судить рано. Браузер судейству не нужен.
"""
from __future__ import annotations

import asyncio
import random
from typing import Protocol

from loguru import logger

from .. import embed
from ..config import ListingsFilter
from ..embed import Embedder
from ..pause import PauseGate
from ..site.hh_fetch import VacancyUnavailable
from ..store import Store
from .shortlist import Shortlist
from .title_fit import TitleJudge

MIN_BODY_LEN = 100


class VacancyFetcher(Protocol):
    async def fetch_vacancy(self, vid_or_url: str) -> tuple[str, str, str]: ...


def vac_text(title: str, body: str) -> str:
    """Текст вакансии для эмбеддинга: заголовок + описание."""
    return f"{title}. {body or ''}".strip()


class PoolEnricher:
    def __init__(
        self,
        store: Store,
        embedder: Embedder,
        flt: ListingsFilter,
        profile: str,
        *,
        fetcher: VacancyFetcher,
        judge: TitleJudge | None = None,
        shortlist: Shortlist | None = None,
        pause_gate: PauseGate | None = None,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._flt = flt
        self._profile = profile
        self._fetcher = fetcher
        # Судья заголовка. None — у профиля не задана target_role: обогащаем как
        # раньше, вердикт остаётся NULL, а порог title_min_fit у такого профиля 0.
        self._judge = judge
        # Кого судить: те же кандидаты, что рассматривает отклик (tasks.shortlist).
        self._shortlist = shortlist
        self._pause = pause_gate

    async def enrich_pool(self, max_items: int | None = None) -> int:
        cap = max_items if max_items is not None else self._flt.enrich_max_per_run
        rows = self._store.candidates_to_enrich(self._profile, cap)
        if not rows:
            logger.info("Пул обогащён: необогащённых вакансий нет.")
            return 0
        logger.info("Обогащение пула (браузер): {} вакансий.", len(rows))
        done = 0
        for vid, title, url in rows:
            if self._pause is not None:
                await self._pause.wait_if_paused()
            logger.info("🔍 Открываю вакансию ({}/{}): {}", done + 1, len(rows), title)
            try:
                body, published, employer = await self._fetcher.fetch_vacancy(url or vid)
            except VacancyUnavailable:
                self._store.mark_unavailable(self._profile, vid)
                self._store.log_event(self._profile, "http_403")
                logger.info("Обогащение: '{}' недоступна (403/404) — помечаю снятой", title)
                continue
            if len(body) < MIN_BODY_LEN:
                logger.warning("Обогащение: пустое описание '{}' — пропускаю", title)
                continue
            vec = self._embedder.encode_one(vac_text(title, body))
            self._store.enrich_row(
                self._profile, vid, body, published or None, embed.to_blob(vec), employer
            )
            self._store.log_event(self._profile, "enriched")
            done += 1
            logger.info("✅ Обогащено ({}): {} · дата {}", done, title, published or "—")
            await self._pace()
        logger.info(
            "Обогащение завершено: {}/{} за проход. Осталось необогащённых: {}",
            done, len(rows), self._store.unenriched_count(self._profile),
        )
        return done

    async def judge_titles(self, max_items: int | None = None) -> int:
        """Вердикты судьи для шортлиста профиля. Возвращает число новых вердиктов.

        Судим только тех, кто может дойти до отклика: у фулстака 18.08 это 11
        вакансий против 282 обогащённых без вердикта — остальные 96% отсеиваются
        группами и порогом косинуса ещё до судьи, и платить за них незачем. Браузер здесь не нужен, поэтому идём без человеческих пауз.
        """
        if self._judge is None or self._shortlist is None:
            return 0
        cap = max_items if max_items is not None else self._flt.enrich_max_per_run
        rows = self._shortlist.unjudged()[:max(0, cap)]
        if not rows:
            return 0
        logger.info("Оценка заголовков (LLM): {} вакансий из шортлиста.", len(rows))
        done = 0
        for vid, title, employer in rows:
            if self._pause is not None:
                await self._pause.wait_if_paused()
            if self._judge_one(vid, title, employer):
                done += 1
        logger.info("Заголовки оценены: {}/{} за проход.", done, len(rows))
        return done

    def _judge_one(self, vid: str, title: str, employer: str) -> bool:
        """Вердикт по заголовку в пул. False — судьи нет либо LLM не ответила."""
        if self._judge is None:
            return False
        verdict = self._judge.score(title, employer or "")
        if verdict is None:
            return False  # вернётся следующим проходом судейства
        fit, why = verdict
        self._store.set_title_fit(self._profile, vid, fit, why)
        logger.info("🎯 Заголовок «{}»: fit={} ({})", title, fit, why or "без пояснения")
        return True

    async def _pace(self) -> None:
        """Короткая человеческая пауза между запросами обогащения."""
        hi = self._flt.enrich_pace_max_seconds
        if hi <= 0:
            return
        delay = random.uniform(self._flt.enrich_pace_min_seconds, hi)
        logger.info("⏳ Пауза {:.0f}с (обогащение)", delay)
        await asyncio.sleep(delay)
