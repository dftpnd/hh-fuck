"""Ответы на вопросы работодателя с ревьюером «максимально коротко».

Проход 1 (question_answer): Qwen отвечает на вопрос от лица соискателя по профилю.
Проход 2 (question_review): ревьюер ужимает ответ до предела (несколько слов /
одно короткое предложение), сохраняя суть. Пустой промпт ревью -> проход 2 пропуск.
"""
from __future__ import annotations

import re

from loguru import logger

from .llm import QwenBrain


class QuestionAnswerer:
    def __init__(self, brain: QwenBrain, answer_system: str, review_system: str) -> None:
        self._brain = brain
        self._answer_system = (answer_system or "").strip()
        self._review_system = (review_system or "").strip()

    def answer(self, question: str, context: str = "") -> str:
        """Короткий ответ на вопрос работодателя. context — описание вакансии."""
        draft = self._brain.complete(
            system=self._answer_system,
            user=(
                (f"Контекст вакансии:\n{context}\n\n" if context else "")
                + f"Вопрос работодателя: {question}\n\nОтветь коротко от первого лица."
            ),
        )
        answer = draft.strip()
        if self._review_system:
            try:
                reviewed = self._brain.complete(
                    system=self._review_system,
                    user=(
                        f"Вопрос: {question}\n\nОтвет: {answer}\n\n"
                        "Сократи ответ до предела, сохранив суть. Верни только ответ."
                    ),
                )
                answer = reviewed.strip() or answer
            except Exception:  # noqa: BLE001 — ревью не должно ронять отклик
                logger.warning("Ревью ответа не удалось — беру черновик")
        return answer

    def choose(self, question: str, options: list[str], context: str = "") -> str:
        """Выбор одного варианта из списка (вопрос с радио-кнопками).

        Просим НОМЕР, а не текст: сверять номер надёжнее, чем перефразированный текст.
        Вернувшийся номер отображаем в ТОЧНЫЙ текст варианта — так вызывающий гарантированно
        сопоставит его с кнопкой. Если номер не распознан (LLM вернул сам текст) — отдаём
        сырой ответ, и сопоставление ложится на match_option вызывающего."""
        numbered = "\n".join(f"{i + 1}. {o}" for i, o in enumerate(options))
        raw = self._brain.complete(
            system=self._answer_system,
            user=(
                (f"Контекст вакансии:\n{context}\n\n" if context else "")
                + f"Вопрос работодателя: {question}\nВарианты ответа:\n{numbered}\n\n"
                "Выбери ОДИН наиболее подходящий вариант и верни ТОЛЬКО его номер — "
                "одно число из списка выше, без текста и пояснений."
            ),
        ).strip()
        idx = self._as_index(raw, len(options))
        if idx is not None:
            return options[idx]
        logger.warning("Выбор варианта: не распознал номер в ответе LLM «{}» — сверю текстом", raw[:60])
        return raw

    @staticmethod
    def _as_index(raw: str, n: int) -> int | None:
        """Номер варианта (1..n) из ответа LLM → индекс 0..n-1. None, если это не «голое»
        число (тогда, возможно, LLM вернул текст варианта — пусть сверяет match_option).
        Строгий fullmatch важен: иначе выхватили бы цифру из текста вроде «Менее 4х лет»."""
        m = re.fullmatch(r"\s*(\d+)[.)\s-]*", raw)
        if not m:
            return None
        idx = int(m.group(1)) - 1
        return idx if 0 <= idx < n else None
