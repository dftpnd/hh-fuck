"""Диалог-вопросник с ботом-работодателем (SRP: провести переписку «вопрос-ответ»).

Отвечаем боту, пока он задаёт новые вопросы, и лишь потом идём дальше. Кнопки в
чате hh — это, как правило, быстрые ВОПРОСЫ кандидата (FAQ), а не ответы: если есть
поле ввода — отвечаем текстом; кнопки жмём только когда поля нет и они не вопросы.
"""
from __future__ import annotations

import asyncio
import re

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

# Маркеры ОТКРЫТОГО вопроса (просят рассказать/описать/перечислить/уточнить детали).
# На такие отвечаем ТОЛЬКО текстом: сайт часто предлагает нерелевантные кнопки-заготовки
# («У меня есть профильный опыт» на «на каких проектах и сколько времени NestJS?»).
_OPEN_Q_MARKERS = (
    "расскажи", "опиши", "поделит", "поделись", "объясни", "перечисли",
    "приведите", "приведи", "на каких", "в каких", "каким образом", "с какими",
    "какой опыт", "какие проекты", "что именно", "уточните",
)
# Длиннее этого ответ по существу не выразить короткой кнопкой-вариантом — отвечаем текстом.
_BTN_MAX_ANSWER_LEN = 40


def _is_open_question(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _OPEN_Q_MARKERS)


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
        """Ответить на последний вопрос работодателя — текстом или кнопкой. Пометку
        сообщения делает вызывающий цикл при успехе.

        ДВА ШАГА (важно для надёжности):
          1) LLM отвечает на вопрос ПО СУЩЕСТВУ обычным текстом — кнопки ему НЕ показываем,
             иначе он лениво хватает похоже звучащую FAQ-подсказку кандидата («У меня есть
             профильный опыт») вместо конкретного ответа на «сколько лет?».
          2) Если работодатель предложил кнопки-варианты — отдельным строгим вызовом
             проверяем, выражает ли КАКАЯ-ТО кнопка РОВНО этот ответ («более 3 лет» для
             «Да, опыт >3 лет»). Да → жмём кнопку (кнопочный вопрос текст не примет — был
             цикл «Да»→переспрос). Нет → отвечаем текстом."""
        quick = await self._adapter.chat_quick_replies()
        can_text = await self._adapter.can_send_text()
        if not quick and not can_text:
            logger.info("Чат {}: ни кнопок, ни поля ввода — пропускаю", chat_id)
            self._store.mark_message(last.id)
            return False

        # Шаг 1 — ответ по существу (кнопки не показываем).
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

        # Шаг 2 — кнопку рассматриваем ТОЛЬКО когда это уместно: есть кнопки И (поля ввода
        # нет ИЛИ вопрос закрытый и ответ короткий). Открытый вопрос / развёрнутый ответ →
        # всегда текст (кнопки-заготовки сайта часто не по теме).
        btn = None
        if quick and self._buttons_worth_trying(last.text, reply, can_text):
            btn = self._button_for_answer(reply, last.text, quick, allow_text=can_text)
        if btn is not None:
            approved = await self._guard.allow(
                kind="кнопка в чат", context=last.text, proposed=btn
            )
            if not approved:
                return False
            try:
                await self._adapter.click_quick_reply(btn)
            except Exception:  # noqa: BLE001 — кнопку не нажали: не зацикливаемся на ней
                logger.warning("Чат {}: не нажал кнопку '{}' среди {} — пропускаю", chat_id, btn, quick)
                self._store.mark_message(last.id)
                return False
            logger.info("✅ Ответил кнопкой в чате: {}", btn)
            return True

        if can_text:
            approved = await self._guard.allow(
                kind="ответ в чат", context=last.text, proposed=reply
            )
            if not approved:
                return False
            await self._adapter.send_chat_reply(reply)
            logger.info("✅ Ответил в чате на: {}", last.text[:60])
            return True

        logger.info("Чат {}: ответ не совпал с кнопкой, а поля ввода нет — пропускаю", chat_id)
        self._store.mark_message(last.id)
        return False

    @staticmethod
    def _buttons_worth_trying(question: str, reply: str, can_text: bool) -> bool:
        """Стоит ли вообще рассматривать кнопку-заготовку вместо текста.
        Нет поля ввода → кнопка единственный способ (да). Иначе кнопка уместна ТОЛЬКО для
        закрытого вопроса с коротким ответом; открытый вопрос или развёрнутый ответ → текст."""
        if not can_text:
            return True
        if _is_open_question(question):
            return False
        return len(reply.strip()) <= _BTN_MAX_ANSWER_LEN

    def _button_for_answer(
        self, reply: str, question: str, quick: list[str], allow_text: bool
    ) -> str | None:
        """Кнопка, выражающая РОВНО ответ `reply`. None → отвечать текстом. Если поля ввода
        нет (allow_text=False), работодатель ЖДЁТ кнопку — выбираем наиболее близкую."""
        tail = (
            "ответь РОВНО: ТЕКСТ."
            if allow_text else
            "выбери НАИБОЛЕЕ близкую по смыслу кнопку (поля ввода нет, ждут кнопку)."
        )
        choice = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                f"Вопрос работодателя: «{question}»\n"
                f"Мой ответ по существу: «{reply}»\n\n"
                f"Кнопки-варианты: {' | '.join(quick)}\n"
                "Кнопку выбирай ТОЛЬКО если вопрос закрытый (да/нет, выбор из вариантов) и "
                "одна кнопка — ПОЛНЫЙ прямой ответ на него, равный моему ответу «более 3 лет» "
                "для «опыт больше 3 лет?»). Общие фразы-заготовки («У меня есть профильный "
                "опыт», «Могу работать в гибком графике», «Где место работы?») НЕ являются "
                "ответом на конкретный вопрос — для них выбирай текст. "
                f"Если подходящей кнопки нет — {tail}"
            ),
        )
        if allow_text and "ТЕКСТ" in choice.upper():
            return None
        return self._match_button(choice, quick)

    @staticmethod
    def _match_button(choice: str, quick: list[str]) -> str | None:
        """Кнопка, если выбор LLM ДОСЛОВНО совпал с вариантом (без пунктуации/регистра)."""
        norm = lambda s: re.sub(r"[\s.,;:!?]+", " ", (s or "").lower()).strip()  # noqa: E731
        c = norm(choice)
        if not c:
            return None
        for q in quick:
            if norm(q) == c:
                return q
        return None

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
