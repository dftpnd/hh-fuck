"""Обогащение пула: по необогащённым вакансиям тянем полное описание и дату публикации,
пересчитываем вектор от полного текста и сохраняем в пул (enriched=1).

Способ добычи HTML вынесен во fetcher (см. site.hh_fetch): страница вакансии hh теперь
за DDoS-Guard и голым GET не отдаётся, поэтому ходим через persistent-браузер той же
сессией, что scan/apply (см. BrowserFetcher). Это тот же вектор, что потом решает подбор
под резюме в apply_from_queue, только теперь считается от ПОЛНОГО описания, а не карточки.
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
        *,
        fetcher: VacancyFetcher,
        pause_gate: PauseGate | None = None,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._flt = flt
        self._fetcher = fetcher
        self._pause = pause_gate

    async def enrich_pool(self, max_items: int | None = None) -> int:
        """Обогатить пул: HTTP-запросом взять ПОЛНОЕ описание + дату публикации, пересчитать
        вектор от полного текста и записать (enriched=1). Возвращает число обогащённых.

        Идём по свежим необогащённым сверху, с короткой человеческой паузой между
        запросами (вежливость к сайту/анти-бот). Резюмируемо: enriched=1 персистится,
        повторный запуск продолжает с недобранных."""
        cap = max_items if max_items is not None else self._flt.enrich_max_per_run
        rows = self._store.candidates_to_enrich(cap)
        if not rows:
            logger.info("Пул обогащён: необогащённых вакансий нет.")
            return 0
        logger.info("Обогащение пула (браузер): {} вакансий.", len(rows))
        done = 0
        for vid, title, url in rows:
            if self._pause is not None:
                await self._pause.wait_if_paused()
            try:
                body, published, employer = await self._fetcher.fetch_vacancy(url or vid)
            except VacancyUnavailable:
                # hh 403/404: вакансия недоступна всем (снята/архив/удалена/ограничена) —
                # помечаем и убираем из очереди, ретраить бессмысленно.
                self._store.mark_unavailable(vid)
                logger.info("Обогащение: '{}' недоступна (403/404) — помечаю снятой", title)
                continue
            if len(body) < MIN_BODY_LEN:
                # Пусто/обрывок со страницы-заглушки — НЕ помечаем enriched, попробуем позже.
                logger.warning("Обогащение: пустое описание '{}' — пропускаю", title)
                continue
            vec = self._embedder.encode_one(vac_text(title, body))
            self._store.enrich_row(
                vid, body, published or None, embed.to_blob(vec), employer
            )
            done += 1
            logger.info("✅ Обогащено ({}): {} · дата {}", done, title, published or "—")
            await self._pace()
        logger.info(
            "Обогащение завершено: {}/{} за проход. Осталось необогащённых: {}",
            done, len(rows), self._store.unenriched_count(),
        )
        return done

    async def _pace(self) -> None:
        """Короткая человеческая пауза между запросами обогащения."""
        hi = self._flt.enrich_pace_max_seconds
        if hi <= 0:
            return
        delay = random.uniform(self._flt.enrich_pace_min_seconds, hi)
        logger.info("⏳ Пауза {:.0f}с (обогащение)", delay)
        await asyncio.sleep(delay)
