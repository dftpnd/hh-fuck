"""Ревьюер сопроводительного письма — второй проход над черновиком.

Идея: первый LLM-проход пишет черновик под вакансию, а этот ревьюер отдельным
запросом ужимает его до пары предложений в живом человеческом стиле. Контакты
НЕ доверяем модели — дописываем их в конец детерминированно (в коде), чтобы
телефон/почта/telegram были дословно верными.
"""
from __future__ import annotations

from loguru import logger

from .llm import QwenBrain


class LetterReviewer:
    def __init__(self, brain: QwenBrain, review_system: str, contacts: str) -> None:
        self._brain = brain
        self._review_system = (review_system or "").strip()
        self._contacts = (contacts or "").strip()

    def refine(self, draft: str, vacancy_title: str) -> str:
        """Черновик -> короткое человеческое письмо + дословный блок контактов."""
        body = draft.strip()
        if self._review_system:
            try:
                reviewed = self._brain.complete(
                    system=self._review_system,
                    user=(
                        f"Вакансия: {vacancy_title}\n\n"
                        f"Черновик письма:\n{draft}\n\n"
                        "Перепиши письмо по правилам. Верни только итоговый текст."
                    ),
                )
                body = reviewed.strip() or body
            except Exception:  # noqa: BLE001 — ревью не должно ронять отклик
                logger.warning("Ревью письма не удалось — беру черновик как есть")
        return self._with_contacts(body)

    def _with_contacts(self, body: str) -> str:
        if not self._contacts:
            return body
        return f"{body}\n\n{self._contacts}"
