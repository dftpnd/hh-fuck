"""Диалог-вопросник с ботом-работодателем (SRP: провести переписку «вопрос-ответ»).

Отвечаем боту, пока он задаёт новые вопросы, и лишь потом идём дальше. Отвечаем ВСЕГДА
своим текстом: кнопки-заготовки чата hh («У меня есть профильный опыт» и т.п.) не
используем — сайт часто предлагает нерелевантные варианты, а не ответ на вопрос.
"""
from __future__ import annotations

import asyncio

from loguru import logger

from ..config import Prompts
from ..llm import QwenBrain
from ..site.base import ChatMessage, SiteAdapter
from ..store import Store
from . import chat_rules
from .guard import ActionGuard
from .rejection import RejectionClassifier

_WAIT_REPLY_TIMEOUT_S = 25  # ждём следующий вопрос бота недолго — иначе «подвисает»
_WAIT_REPLY_POLL_S = 3
_MAX_QA_TURNS = 8
# Метка от LLM «отвечать не на что» (нет вопроса) — тогда молчим и идём дальше.
_NO_REPLY = "НЕ_ОТВЕЧАТЬ"


class DialogResponder:
    def __init__(
        self, adapter: SiteAdapter, brain: QwenBrain, store: Store,
        guard: ActionGuard, prompts: Prompts, rejection: RejectionClassifier,
    ) -> None:
        self._adapter = adapter
        self._brain = brain
        self._store = store
        self._guard = guard
        self._prompts = prompts
        self._rejection = rejection

    async def respond(self, chat_id: str, messages: list[ChatMessage]) -> bool:
        """Провести переписку: отвечать, пока бот задаёт новые вопросы. True — если
        хоть раз ответили."""
        last = messages[-1]
        answered_any = False
        seen_ids = {m.id for m in messages}
        for _ in range(_MAX_QA_TURNS):
            if not await self._answer_once(chat_id, messages, last):
                break
            answered_any = True
            self._store.mark_message(last.id)
            new_msgs = await self._wait_employer_message(chat_id, seen_ids)
            if not new_msgs:
                break  # нет нового сообщения → вопросы кончились
            messages = new_msgs
            last = messages[-1]
            seen_ids = {m.id for m in messages}
            if self._rejection.is_rejection(last.text):
                try:
                    await self._adapter.leave_chat()
                    logger.info("🚪 Отказ по ходу опроса — вышел: {}", last.text[:60])
                except Exception:  # noqa: BLE001
                    logger.exception("Не удалось выйти из чата {}", chat_id)
                break
            if chat_rules.looks_final(last.text):
                self._store.mark_message(last.id)
                logger.info("Бот завершил опрос: {}", last.text[:60])
                break
            if chat_rules.is_human_sender(last.author_name):
                logger.info("По ходу опроса написал человек ({}) — дальше сам", last.author_name)
                break
        return answered_any

    async def _answer_once(
        self, chat_id: str, messages: list[ChatMessage], last: ChatMessage
    ) -> bool:
        """Ответить на последнее сообщение работодателя ТЕКСТОМ. Кнопки-заготовки сайта
        НЕ используем — они часто нерелевантны («У меня есть профильный опыт» на «на каких
        проектах NestJS?»); всегда пишем ответ по существу своими словами. Пометку сообщения
        делает вызывающий цикл при успехе."""
        if not await self._adapter.can_send_text():
            logger.info("Чат {}: нет поля ввода — не отвечаю (кнопки-заготовки не жмём)", chat_id)
            self._store.mark_message(last.id)
            return False

        reply = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                "Переписка с работодателем (снизу — новее):\n"
                + self._transcript(messages)
                + "\n\nОтветь на ПОСЛЕДНЕЕ сообщение работодателя ПО СУЩЕСТВУ:\n"
                "— ГЛАВНОЕ: если в сообщении есть КОНКРЕТНЫЙ вопрос — ОТВЕТЬ на него по "
                "существу, опираясь на переписку и профиль. «Расскажите/опишите, на каких "
                "проектах и сколько времени вы использовали X», «какой у вас опыт с Y» — это "
                "КОНКРЕТНЫЕ вопросы, на них нужно ОТВЕТИТЬ (а НЕ подтверждать готовность);\n"
                "— ТОЛЬКО если это ОБЩЕЕ приглашение без конкретного вопроса («ответьте, "
                "пожалуйста, на вопросы», «готовы продолжить?», «напишите, если готовы») — "
                "подтверди готовность РОВНО фразой: «Да, готов ответить, задавайте вопросы»;\n"
                "— если это подтверждение получения / благодарность / завершение опроса / "
                "прощание / отказ (например «спасибо», «записал», «передам работодателю», "
                "«ответы приняты», «с вами свяжутся») ИЛИ любой текст, где от нас ничего не "
                "ждут — ответь РОВНО одним словом: " + _NO_REPLY + ".\n"
                "Коротко, конкретно, без вымысла и вежливостей."
            ),
        )
        if _NO_REPLY in reply.upper() or not reply.strip():
            logger.info("Чат {}: вопроса нет — не отвечаю ({})", chat_id, last.text[:50])
            self._store.mark_message(last.id)
            return False

        approved = await self._guard.allow(
            kind="ответ в чат", context=last.text, proposed=reply
        )
        if not approved:
            return False
        await self._adapter.send_chat_reply(reply)
        logger.info("✅ Ответил в чате на: {}", last.text[:60])
        return True

    async def _wait_employer_message(
        self, chat_id: str, seen_ids: set[str]
    ) -> list[ChatMessage] | None:
        """Ждём следующий ход работодателя (сообщение с id не из seen_ids). None — если
        за таймаут ничего не пришло (вопросы кончились)."""
        waited = 0
        while waited < _WAIT_REPLY_TIMEOUT_S:
            await asyncio.sleep(_WAIT_REPLY_POLL_S)
            waited += _WAIT_REPLY_POLL_S
            try:
                msgs = await self._adapter.read_chat(chat_id)
            except Exception:  # noqa: BLE001
                continue
            if any(m.author != "me" and m.id not in seen_ids for m in msgs):
                logger.info("Бот прислал следующий вопрос — отвечаю дальше")
                return msgs
        return None

    @staticmethod
    def _transcript(messages: list[ChatMessage], limit: int = 10) -> str:
        rows = []
        for m in messages[-limit:]:
            who = "Я" if m.author == "me" else "Работодатель"
            rows.append(f"{who}: {m.text}")
        return "\n".join(rows)
