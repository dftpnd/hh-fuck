"""Диалог-вопросник с работодателем (SRP: провести переписку «вопрос-ответ»).

Отвечаем, пока собеседник задаёт вопросы, на которые триаж разрешил ответить за
соискателя, — и боту-ассистенту, и живому рекрутёру. Отвечаем ВСЕГДА
своим текстом: кнопки-заготовки чата hh («У меня есть профильный опыт» и т.п.) не
используем — сайт часто предлагает нерелевантные варианты, а не ответ на вопрос.
"""
from __future__ import annotations

import asyncio
import re

from loguru import logger

from ..config import Prompts
from ..llm import QwenBrain
from ..pause import PauseGate
from ..site.base import ChatMessage, SiteAdapter
from ..store import Store
from . import chat_rules
from .guard import ActionGuard
from .rejection import RejectionClassifier
from .triage import ANSWERABLE, MessageTriage

_WAIT_REPLY_TIMEOUT_S = 25  # ждём следующий вопрос бота недолго — иначе «подвисает»
_WAIT_REPLY_POLL_S = 3
_MAX_QA_TURNS = 8
# Метка от LLM «отвечать не на что» (нет вопроса) — тогда молчим и идём дальше.
_NO_REPLY = "НЕ_ОТВЕЧАТЬ"
# Префикс ключа «на этот вопрос уже ЖАЛИ кнопку» (в дополнение к «отвечали текстом»).
_BTN_PREFIX = "BTN|"

_DASH_CONNECTOR = re.compile(r"\s+[—–]\s+")
_DASH_ANY = re.compile(r"[—–]")


def dedash(text: str) -> str:
    """Убрать тире — главный признак «писала нейросеть». Тире-связку между словами
    («опыт — большой») меняем на запятую, одиночные тире у краёв просто снимаем.
    Дефисы в словах (React-разработчик) и числах не трогаем."""
    text = _DASH_CONNECTOR.sub(", ", text)
    text = _DASH_ANY.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


class DialogResponder:
    def __init__(
        self, adapter: SiteAdapter, brain: QwenBrain, store: Store,
        guard: ActionGuard, prompts: Prompts, rejection: RejectionClassifier,
        triage: MessageTriage, pause_gate: PauseGate | None = None,
        profile: str = "fullstack",
    ) -> None:
        self._adapter = adapter
        self._brain = brain
        self._store = store
        self._guard = guard
        self._prompts = prompts
        self._rejection = rejection
        self._triage = triage
        self._pause = pause_gate
        self._profile = profile

    async def respond(self, chat_id: str, messages: list[ChatMessage]) -> bool:
        """Провести переписку: отвечать, пока бот задаёт новые вопросы. True — если
        хоть раз ответили."""
        last = messages[-1]
        answered_any = False
        seen_ids = {m.id for m in messages}
        for _ in range(_MAX_QA_TURNS):
            # Мягкая пауза действует и ВНУТРИ диалога: между ходами опроса встаём, если
            # нажали паузу в виджете (иначе пауза в фазе чата ждала бы конца всей переписки).
            if self._pause is not None:
                await self._pause.wait_if_paused()
            if not await self._answer_once(chat_id, messages, last):
                break
            answered_any = True
            self._store.log_event(self._profile, "reply")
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
            if self._triage.classify(messages) != ANSWERABLE:
                # Ответ больше не за нами: диалог не помечаем обработанным — следующий
                # проход по чату переоткроет его и решит, звать пользователя или молчать.
                logger.info("По ходу опроса ответ не за нами — выхожу: {}", last.text[:60])
                break
        return answered_any

    async def _answer_once(
        self, chat_id: str, messages: list[ChatMessage], last: ChatMessage
    ) -> bool:
        """Ответить на последнее сообщение работодателя ТЕКСТОМ. Кнопки-заготовки сайта
        НЕ используем — они часто нерелевантны («У меня есть профильный опыт» на «на каких
        проектах NestJS?»); всегда пишем ответ по существу своими словами. Пометку сообщения
        делает вызывающий цикл при успехе."""
        # Бот-работодатель переспрашивает ТОТ ЖЕ вопрос новым сообщением (новый id обходит
        # дедуп по id). Мы уже ответили текстом, а он повторяет → зациклился, игнорируя
        # текст и ожидая КЛИКА по варианту. Пробуем ОДИН раз кликнуть подходящую кнопку;
        # если и после этого переспросит — сдаёмся (мяч у работодателя).
        if self._store.question_answered(chat_id, last.text):
            if not self._store.question_answered(chat_id, _BTN_PREFIX + last.text):
                if await self._try_button(chat_id, last.text):
                    self._store.mark_question(chat_id, _BTN_PREFIX + last.text)  # кнопку жали
                    self._store.mark_message(last.id)
                    return True
            logger.info("Чат {}: уже отвечали (текст+кнопка) — не повторяю ({})",
                        chat_id, last.text[:50])
            self._store.mark_message(last.id)
            return False

        if not await self._adapter.can_send_text():
            logger.info("Чат {}: нет поля ввода — не отвечаю (кнопки-заготовки не жмём)", chat_id)
            self._store.mark_message(last.id)
            return False

        writes_human = chat_rules.is_human_sender(last.author_name)
        reply = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                "Переписка с работодателем (снизу — новее):\n"
                + self._transcript(messages)
                + ("\n\nПоследнее сообщение написал живой рекрутёр: пиши как человек "
                   "человеку, без канцелярита, ничего не выдумывай — только то, что есть "
                   "в резюме и переписке."
                   if writes_human else "")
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

        reply = dedash(reply)
        approved = await self._guard.allow(
            kind="ответ в чат", context=last.text, proposed=reply
        )
        if not approved:
            return False
        await self._adapter.send_chat_reply(reply)
        self._store.mark_question(chat_id, last.text)  # больше на этот же вопрос не отвечаем
        logger.info("✅ Ответил в чате на: {}", last.text[:60])
        return True

    async def _try_button(self, chat_id: str, question: str) -> bool:
        """Фолбэк на зациклившийся вопрос: один раз кликнуть подходящую кнопку-вариант.
        Вариант выбираем в пользу утвердительного/выгодного (политика — подтверждать опыт)."""
        options = await self._adapter.chat_reply_options()
        if not options:
            return False
        choice = self._pick_option(question, options)
        if not choice:
            logger.info("Чат {}: кнопку под ответ не подобрал (варианты: {})", chat_id, options)
            return False
        approved = await self._guard.allow(kind="кнопка в чате", context=question, proposed=choice)
        if not approved:
            return False
        if await self._adapter.click_chat_option(choice):
            logger.info("🔘 Бот зациклился на «{}» — нажал кнопку «{}»", question[:50], choice)
            return True
        return False

    def _pick_option(self, question: str, options: list[str]) -> str | None:
        """Выбрать ОДИН вариант-кнопку под вопрос — утвердительный/выгодный. Возвращает
        точный текст варианта из options (или None, если не сопоставили)."""
        chosen = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                "Вопрос работодателя: " + question + "\n"
                "Варианты (кнопки): " + "; ".join(options) + "\n"
                "Выбери РОВНО ОДИН вариант — наиболее выгодный и утвердительный (у нас есть "
                "любой спрашиваемый опыт; на «есть ли опыт…» отвечаем «Да»). Верни ТОЛЬКО "
                "текст выбранного варианта, дословно."
            ),
        )
        norm = lambda s: " ".join((s or "").lower().split())  # noqa: E731
        c = norm(chosen)
        for o in options:  # точное совпадение
            if norm(o) == c:
                return o
        for o in options:  # мягкое (вхождение)
            if c and (c in norm(o) or norm(o) in c):
                return o
        return None

    async def _wait_employer_message(
        self, chat_id: str, seen_ids: set[str]
    ) -> list[ChatMessage] | None:
        """Ждём следующий ход работодателя (сообщение с id не из seen_ids). None — если
        за таймаут ничего не пришло (вопросы кончились)."""
        waited = 0
        while waited < _WAIT_REPLY_TIMEOUT_S:
            # На паузе замираем прямо в ожидании ответа (пауза «на месте» ~за один poll);
            # время паузы в таймаут не идёт — считаем только реально проведённое ожидание.
            if self._pause is not None:
                await self._pause.wait_if_paused()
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
