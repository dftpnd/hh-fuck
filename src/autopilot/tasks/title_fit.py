"""Судья заголовка вакансии (SRP): балл 0-10 за соответствие целевой роли профиля.

Зачем отдельно от эмбеддинга. Вектор вакансии считается от `заголовок + всё
описание`, где заголовок — около процента токенов, и в косинусе он тонет. На
живом пуле 18.08 «Senior Go разработчик» набрал 0.505 при медиане пула 0.504:
для эмбеддинга это средняя айтишная вакансия, и фулстак-профиль на неё
откликнулся. Судья смотрит ТОЛЬКО на заголовок (описание уже учтено вектором)
и сравнивает его с коротким target_role профиля, а не с резюме — резюме тянет
за собой весь когда-либо тронутый стек и оправдывает что угодно.

Балл, а не да/нет: порог крутится в конфиге без пересчёта вердиктов пула.

Сбой LLM или мусор в ответе — None («не судили»), НЕ ноль. Отличать «модель
сказала мимо» от «модель не ответила» должен вызывающий: первое — приговор
навсегда, второе вернётся в следующий проход.
"""
from __future__ import annotations

import json
import re

from loguru import logger

from ..llm import QwenBrain

MAX_FIT = 10
# Причину показываем в логах и виджете — режем, чтобы болтливая модель не
# растащила строку лога на экран.
_WHY_LIMIT = 200


class TitleJudge:
    def __init__(self, brain: QwenBrain, system: str, target_role: str) -> None:
        self._brain = brain
        self._system = (system or "").strip()
        self._target_role = (target_role or "").strip()

    def score(self, title: str, employer: str = "") -> tuple[int, str] | None:
        """(балл 0-10, причина) или None, если вердикта нет (сбой/мусор в ответе).

        Битый ответ переспрашиваем один раз: живой DeepSeek примерно на 4% запросов
        обрывает JSON на полуслове («{"fit»), и вторая попытка почти всегда даёт
        нормальный вердикт. Сбой транспорта не переспрашиваем — он уже отретраен
        внутри QwenBrain, и повтор только удвоит ожидание.
        """
        user = self._prompt(title, employer)
        for attempt in (1, 2):
            try:
                raw = self._brain.complete(system=self._system, user=user)
            except Exception as exc:  # noqa: BLE001 — без вердикта, но не роняем проход
                logger.warning("Судья заголовка не ответил на «{}»: {}", title, exc)
                return None
            verdict = _parse(raw)
            if verdict is not None:
                return verdict
            logger.warning(
                "Судья заголовка вернул не JSON на «{}» (попытка {}): {}",
                title, attempt, raw[:120],
            )
        return None

    def _prompt(self, title: str, employer: str) -> str:
        who = f"\nРаботодатель: {employer}" if employer else ""
        return (
            f"Целевая роль соискателя:\n{self._target_role}\n\n"
            f"Заголовок вакансии: {title}{who}\n\n"
            "Насколько заголовок соответствует целевой роли? Оцени от 0 до 10, где "
            "10 — ровно та роль, которую соискатель ищет, 5 — смежная (часть стека "
            "совпадает, направление другое), 0 — чужая профессия или неподходящий "
            "грейд. Смотри только на заголовок: описание вакансии оценивается "
            "отдельно.\n"
            'Ответь строго JSON: {"fit": <число 0-10>, "why": "<до 10 слов>"}'
        )


def _parse(raw: str) -> tuple[int, str] | None:
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    fit = _as_fit(data.get("fit"))
    if fit is None:
        return None
    why = str(data.get("why") or "").strip()
    return fit, why[:_WHY_LIMIT]


def _as_fit(value: object) -> int | None:
    """Балл из ответа модели: число или строка-число, округлённый и зажатый в 0..10."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        # Модели любят писать «8/10» или «8 баллов» — берём первое число.
        m = re.search(r"-?\d+(?:[.,]\d+)?", value)
        if m is None:
            return None
        value = m.group().replace(",", ".")
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return max(0, min(MAX_FIT, round(num)))
