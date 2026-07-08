"""Классификатор ПОЗИТИВНОГО исхода отклика (SRP, зеркало RejectionClassifier).
Двухступенчато: дешёвый keyword-гейт → подтверждение LLM. Используется только для
TG-уведомлений; при любом сбое считаем «не позитив» (лучше пропустить, чем ложный пинг).
"""
from __future__ import annotations

from loguru import logger

from ..llm import QwenBrain
from . import chat_rules


class PositiveClassifier:
    def __init__(self, brain: QwenBrain) -> None:
        self._brain = brain

    def is_positive(self, text: str) -> bool:
        """Позитивный ли исход (приглашение/интерес/оффер). Без keyword — LLM не зовём."""
        if not chat_rules.positive_keyword_hit(text):
            return False
        try:
            verdict = self._brain.complete_json(
                system=(
                    "Ты классифицируешь сообщение работодателя в чате по отклику на "
                    "вакансию. Отвечай строго JSON без пояснений."
                ),
                user=(
                    f"Сообщение работодателя: «{text}»\n\n"
                    "Это ПОЗИТИВНЫЙ исход для соискателя — приглашение на собеседование, "
                    "интерес к кандидату, оффер или просьба связаться/созвониться "
                    "(а НЕ рутинный вопрос анкеты и НЕ отказ)? "
                    'Ответь: {"positive": true} или {"positive": false}.'
                ),
            )
        except Exception:  # noqa: BLE001 — сбой LLM не должен слать ложный пинг
            logger.exception("LLM-классификация позитива не удалась — считаю не позитивом")
            return False
        return bool(verdict.get("positive"))
