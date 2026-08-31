"""Шортлист профиля (SRP): кто из пула вообще может дойти до отклика.

Один источник правды для двух потребителей:
  * ListingHunter — берёт кандидатов и досортировывает их по релевантности;
  * PoolEnricher  — судит заголовки РОВНО этого набора.

Раньше отбор жил внутри _rank_candidates, и судья его не видел: судили весь
обогащённый пул. На живых данных 18.08 у фулстака шортлист — 11 вакансий из 282
обогащённых (стоп-слова 282→69, порог косинуса 69→11), то есть 96% вердиктов
были бы куплены впустую.

Фильтры идут дешёвый→дорогой: группы — сравнение строк, косинус — матрица
векторов. Отсева по стоп-словам заголовка здесь больше нет: он резал вслепую
(27.08 у бэкенда 511 вакансий из 671, включая «Senior Fullstack Engineer
(Go/TypeScript)» с косинусом 0.644) и дублировал вердикт судьи. «Свой ли это
заголовок» целиком решает судья (tasks.title_fit), и балл судьи здесь НЕ
учитывается: судья обязан видеть тех, кого ещё не судил.
"""
from __future__ import annotations

import numpy as np
from loguru import logger

from .. import embed
from ..embed import Embedder
from ..store import Store


class Shortlist:
    def __init__(
        self,
        store: Store,
        embedder: Embedder,
        profile: str,
        profile_text: str,
        *,
        groups: list[str] | None = None,
        min_similarity: float = 0.0,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._profile = profile
        self._profile_text = profile_text or ""
        # Allow-list групп поиска профиля: в пуле лежат строки чужих/старых групп
        # (сканы до пер-профильного пула). Пусто — весь пул.
        self._groups = list(groups) if groups else []
        self._min_sim = min_similarity
        self._pvec: np.ndarray | None = None

    def profile_vec(self) -> np.ndarray:
        """Вектор резюме профиля (считаем один раз)."""
        if self._pvec is None:
            self._pvec = self._embedder.encode_one(self._profile_text)
        return self._pvec

    def candidates(self) -> list[tuple[float, tuple]]:
        """[(косинус, строка пула)] — всё, что может дойти до отклика, без сортировки.

        Строка пула — как её отдаёт Store.candidates_for: (vacancy_id, group_name,
        title, url, body, embedding, published_at, employer, enriched, title_fit).
        """
        rows = self._store.candidates_for(self._profile)
        rows = self._own_groups(rows)
        rows = self._enriched(rows)
        if not rows:
            return []
        mat = np.array([embed.from_blob(r[5]) for r in rows], dtype=np.float32)
        scores = embed.cosine_scores(self.profile_vec(), mat)
        picked = [(float(s), r) for s, r in zip(scores, rows) if float(s) >= self._min_sim]
        cut = len(rows) - len(picked)
        if cut:
            # Лучший score — ДО отсева: если он сам ниже порога, значит порог задран
            # выше потолка шкалы этого резюме, и пул не «кончился», а выкошен. Без
            # этой строки отсев был единственным молчаливым фильтром из четырёх.
            logger.info(
                "Ниже порога {:.2f} (пропускаю): {} из {} вакансий (лучший score={:.3f}).",
                self._min_sim, cut, len(rows), float(max(scores)),
            )
        return picked

    def unjudged(self) -> list[tuple[str, str, str]]:
        """(vacancy_id, title, employer) шортлиста без вердикта судьи заголовка.

        Заодно кладём размер в profile_meta: виджет решает «звать ли судью» по
        summary, и до этого смотрел на unjudged_count по ВСЕМУ пулу. Тот считает
        и подпороговых — судья их не видит, число не падает, и виджет уходил
        в бесконечный круг судейств по нулю вердиктов.
        """
        rows = [
            (r[0], r[2] or "", r[7] or "")
            for _score, r in self.candidates()
            if r[9] is None
        ]
        self._store.set_unjudged_shortlist(self._profile, len(rows))
        return rows

    def _own_groups(self, rows: list[tuple]) -> list[tuple]:
        if not self._groups:
            return rows
        foreign = sum(1 for r in rows if r[1] not in self._groups)
        if foreign:
            logger.info("Вне групп профиля (пропускаю): {} вакансий из пула.", foreign)
        return [r for r in rows if r[1] in self._groups]

    @staticmethod
    def _enriched(rows: list[tuple]) -> list[tuple]:
        """Необогащённые вон: их вектор считан от карточки, а не полного описания,
        и подбор врёт — на них НЕ откликаемся и их же рано судить."""
        skipped = sum(1 for r in rows if not r[8])
        if skipped:
            logger.warning(
                "⚠️ {} необогащённых вакансий в пуле — на них не откликаюсь, "
                "сначала нужен проход обогащения (✨ в виджете).", skipped,
            )
        return [r for r in rows if r[8]]
