"""Классификатор отказа работодателя (SRP: единственная ответственность — решить,
отказ ли это). Двухступенчато: дешёвый keyword-гейт → подтверждение LLM.
"""
from __future__ import annotations

from loguru import logger

from ..llm import QwenBrain
from . import chat_rules


class RejectionClassifier:
    def __init__(self, brain: QwenBrain) -> None:
        self._brain = brain

    def is_rejection(self, text: str) -> bool:
        """Окончательный отказ ли сообщение. Без keyword-совпадений LLM не зовём."""
        if not chat_rules.reject_keyword_hit(text):
            return False
        try:
            verdict = self._brain.complete_json(
                system=(
                    "Ты классифицируешь сообщение работодателя в чате по отклику на "
                    "вакансию. Отвечай строго JSON без пояснений."
                ),
                user=(
                    f"Сообщение работодателя: «{text}»\n\n"
                    "Это ОКОНЧАТЕЛЬНЫЙ отказ соискателю (кандидатуру отклонили, не "
                    "готовы предложить работу, выбрали другого, вакансия закрыта)? "
                    'Ответь: {"rejection": true} или {"rejection": false}.'
                ),
            )
        except Exception:  # noqa: BLE001 — при сбое LLM НЕ выходим из чата
            logger.exception("LLM-классификация отказа не удалась — считаю не отказом")
            return False
        return bool(verdict.get("rejection"))
