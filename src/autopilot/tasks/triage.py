"""Триаж последнего сообщения работодателя (SRP): что с ним делать дальше.

Три исхода, взаимоисключающих:
  ANSWERABLE — есть конкретный вопрос, ответим сами из резюме и переписки
               (в том числе живому рекрутёру) → DialogResponder;
  NEEDS_USER — нужен именно пользователь (слоты, деньги, сроки, личный контакт,
               оффер) → пинг в Telegram;
  NOISE      — ответа не ждут (статус-уведомление, благодарность, сводка
               ИИ-помощника, приглашение «ответьте кнопкой») → молчим.

Дешёвые детерминированные маркеры отсекаются до LLM. Сбой LLM = NEEDS_USER:
лучше лишний пинг, чем потерянный диалог.
"""
from __future__ import annotations

from loguru import logger

from ..llm import QwenBrain
from ..site.base import ChatMessage
from . import chat_rules

ANSWERABLE = "answerable"
NEEDS_USER = "needs_user"
NOISE = "noise"

_ROUTE_BY_LLM_KEY = {"answer": ANSWERABLE, "user": NEEDS_USER, "none": NOISE}
_TRANSCRIPT_LIMIT = 8


class MessageTriage:
    def __init__(self, brain: QwenBrain) -> None:
        self._brain = brain

    def classify(self, messages: list[ChatMessage]) -> str:
        last = messages[-1]
        text = last.text or ""
        if chat_rules.looks_like_assistant_digest(text):
            logger.info("Триаж: сводка ИИ-помощника — молчим ({})", text[:50])
            return NOISE
        if chat_rules.looks_like_vacancy_invitation(text):
            logger.info("Триаж: приглашение бота-помощника — молчим ({})", text[:50])
            return NOISE
        try:
            verdict = self._brain.complete_json(
                system=(
                    "Ты маршрутизируешь переписку соискателя с работодателем на hh. "
                    "Отвечай строго JSON без пояснений."
                ),
                user=self._prompt(messages),
            )
        except Exception:  # noqa: BLE001 — без LLM отдаём диалог человеку, а не молчим
            logger.exception("Триаж не удался — считаю, что нужен пользователь")
            return NEEDS_USER
        route = _ROUTE_BY_LLM_KEY.get(str(verdict.get("route", "")).strip().lower())
        if route is None:
            logger.warning("Триаж вернул неизвестный маршрут {} — отдаю пользователю", verdict)
            return NEEDS_USER
        logger.info("Триаж: {} ({})", route, text[:60])
        return route

    def _prompt(self, messages: list[ChatMessage]) -> str:
        last = messages[-1]
        who = "живой рекрутёр" if chat_rules.is_human_sender(last.author_name) else "бот-ассистент"
        return (
            "Переписка (снизу — новее):\n"
            + self._transcript(messages)
            + f"\n\nПоследнее сообщение написал {who}. Определи, что с ним делать:\n"
            '— "answer": в сообщении есть конкретный вопрос, на который можно ответить '
            "за соискателя по его резюме и переписке — про опыт, стек, грейд, готовность "
            "(«готовы выполнить тестовое?», «какой у вас опыт с X?», «оформление по ГПХ "
            "подходит?», «хотите, расскажу подробнее?», «готовы обсудить детали?»);\n"
            '— "user": нужен сам соискатель — назвать удобное время или слоты '
            "собеседования, зарплата, ставка, сроки и стоимость работы, оценка «возьмётесь "
            "ли», просьба написать в личку или другой мессенджер, приглашение на созвон, "
            "оффер;\n"
            '— "none": ответа не ждут — уведомление о статусе («продолжаем рассматривать», '
            "«рассмотрим ваше резюме»), благодарность, прощание, отказ, пересказ уже "
            "заданных вопросов и наших же ответов.\n"
            "Если в сообщении есть и отвечаемый вопрос, и то, что требует соискателя — "
            'выбирай "user".\n'
            'Ответь: {"route": "answer"} или {"route": "user"} или {"route": "none"}.'
        )

    @staticmethod
    def _transcript(messages: list[ChatMessage]) -> str:
        rows = []
        for m in messages[-_TRANSCRIPT_LIMIT:]:
            who = "Я" if m.author == "me" else "Работодатель"
            rows.append(f"{who}: {m.text}")
        return "\n".join(rows)
