"""Задача: отвечать в чатах с работодателями.

Логика без опоры на фильтр «непрочитанные» (прочитано ≠ отвечено): проходим
диалоги и отвечаем там, где ПОСЛЕДНЕЕ сообщение — от работодателя (значит мы ещё
не ответили). Дедуп по id последнего сообщения, чтобы не отвечать дважды.
"""
from __future__ import annotations

import asyncio
import random

from loguru import logger

from ..config import Prompts
from ..llm import QwenBrain
from ..site.base import ChatMessage, SiteAdapter
from ..store import Store
from .guard import ActionGuard

# Сколько последних диалогов проверять за проход (анти-нагрузка/анти-детект).
# Список теперь прокручивается целиком (chat_ids), но обрабатываем верхние N —
# свежие диалоги (в т.ч. сегодняшние отказы) всегда наверху списка.
_MAX_CHATS_PER_RUN = 30
# Ожидание подтверждения «ответы приняты» от бота работодателя перед след. диалогом.
_CONFIRM_TIMEOUT_S = 45
_CONFIRM_POLL_S = 3

# Очистка списка диалогов: выходим из чатов с отказом (любой давности) и из любых
# чатов старше этого возраста (независимо от статуса). 30 дней = ~1 месяц.
_CLEANUP_MAX_AGE_DAYS = 30
# Задержка между выходами (по-человечески, чтобы не частить). Секунды.
_CLEANUP_DELAY_S = (2.0, 5.0)

# Маркеры отказа: НЕОБХОДИМОЕ условие (гейт перед LLM). Точность важнее полноты —
# выход из чата необратим, поэтому лучше пропустить нестандартную формулировку,
# чем ошибочно покинуть живой диалог. Итоговое решение подтверждает LLM.
_REJECT_MARKERS = (
    "отказ",
    "к сожалению",
    "отклон",  # отклонена/отклонили/отклонён
    "не готовы предложить",
    "не подош",  # не подошли/не подошла кандидатура
    "не подходит",
    "не подходите",
    "выбрали другого",
    "выбор пал",
    "вакансия закрыта",
    "позиция закрыта",
    "не будем продолжать",
    "приняли решение отказ",
)


class ChatResponder:
    def __init__(
        self,
        adapter: SiteAdapter,
        brain: QwenBrain,
        store: Store,
        guard: ActionGuard,
        prompts: Prompts,
    ) -> None:
        self._adapter = adapter
        self._brain = brain
        self._store = store
        self._guard = guard
        self._prompts = prompts

    async def run_once(self) -> None:
        await self._adapter.open_chat()
        chat_ids = await self._adapter.chat_ids()
        logger.info("Диалогов в чате: {}", len(chat_ids))

        answered = 0
        for chat_id in chat_ids[:_MAX_CHATS_PER_RUN]:
            try:
                if await self._handle_chat(chat_id):
                    answered += 1
            except Exception:  # noqa: BLE001 — один диалог не должен ронять проход
                logger.exception("Ошибка в диалоге {}", chat_id)
        logger.info("Чат: обработано диалогов, отвечено — {}", answered)

    async def cleanup_stale(self, dry_run: bool = False) -> list:
        """Выйти из диалогов с ОТКАЗОМ и из диалогов старше _CLEANUP_MAX_AGE_DAYS.

        Правило берётся прямо из списка (статус «Отказ» + дата ячейки) — без
        открытия каждого чата. При dry_run только логируем план, не выходим.
        Возвращает список ChatEntry-кандидатов на выход.
        """
        await self._adapter.open_chat()
        entries = await self._adapter.chat_list_entries()
        targets = [
            e for e in entries
            if e.rejected or e.age_days > _CLEANUP_MAX_AGE_DAYS
        ]
        logger.info(
            "Очистка чатов: всего {}, под выход {} (отказы + старше {}д){}",
            len(entries), len(targets), _CLEANUP_MAX_AGE_DAYS,
            " [DRY-RUN]" if dry_run else "",
        )
        for e in targets:
            reason = "отказ" if e.rejected else f"старше {_CLEANUP_MAX_AGE_DAYS}д"
            logger.info(
                "  → [{}] {} | {} | {} ({})",
                reason, e.employer or "?", (e.title or "?")[:45], e.when_text, e.id,
            )
        if dry_run:
            return targets
        left = 0
        for e in targets:
            try:
                await self._adapter.leave_chat_by_id(e.id)
                left += 1
                logger.info("🚪 вышел ({}/{}): {}", left, len(targets), e.employer or e.id)
            except Exception:  # noqa: BLE001 — один диалог не должен ронять очистку
                logger.exception("Не удалось выйти из чата {}", e.id)
            await asyncio.sleep(random.uniform(*_CLEANUP_DELAY_S))
        logger.info("Очистка чатов завершена: вышел из {}/{}", left, len(targets))
        return targets

    async def _handle_chat(self, chat_id: str) -> bool:
        messages = await self._adapter.read_chat(chat_id)
        if not messages:
            return False
        last = messages[-1]
        # Реагируем, только если последнее сообщение — от работодателя (не наше).
        if last.author == "me":
            return False
        # Отказ → выходим из чата (без ответа), чтобы разгрузить список диалогов.
        # ВАЖНО: проверяем ДО гейта message_seen и НЕ помечаем сообщение — успешный
        # выход сам убирает диалог из списка, а при неудаче (напр. не нашли кнопку)
        # попробуем в следующий проход. Раньше отказ помечался прочитанным до попытки
        # выхода: если выход падал — диалог «залипал» и больше не ретраился.
        if self._is_rejection(last.text):
            try:
                await self._adapter.leave_chat()
                logger.info("🚪 Отказ — вышел из чата: {}", last.text[:60])
                return True
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось выйти из чата после отказа {}", chat_id)
                return False
        if self._store.message_seen(last.id):
            return False  # это сообщение уже обработано
        # Отвечаем только на сообщения, полученные СЕГОДНЯ.
        if not last.today:
            return False

        before_ids = {m.id for m in messages}

        # 1) Кнопки быстрого ответа (Да/Нет/…) — приоритетнее свободного текста:
        #    работодатель-бот ждёт именно нажатия, а textarea при этом часто нет.
        quick = await self._adapter.chat_quick_replies()
        if quick:
            return await self._reply_with_button(chat_id, messages, last, quick, before_ids)

        # 2) Свободный текст — только если поле ввода реально доступно. На закрытых
        #    диалогах (не пойманных как отказ) поле бывает задизейблено: отвечать
        #    нечем — помечаем сообщение обработанным, чтобы не ретраить каждый проход
        #    (иначе send_chat_reply молотит таймаут 5с и сыплет ошибки).
        if not await self._adapter.can_send_text():
            logger.info(
                "Чат {}: поле ввода недоступно (диалог закрыт) — пропускаю", chat_id
            )
            self._store.mark_message(last.id)
            return False

        reply = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                "Переписка с работодателем (снизу — новее):\n"
                + self._transcript(messages)
                + "\n\nНапиши ответ на последнее сообщение работодателя."
            ),
        )
        approved = await self._guard.allow(
            kind="ответ в чат", context=last.text, proposed=reply
        )
        if not approved:
            return False

        await self._adapter.send_chat_reply(reply)
        self._store.mark_message(last.id)
        logger.info("✅ Ответил в чате на: {}", last.text[:60])
        # Ждём, пока бот работодателя подтвердит приём, и только потом идём дальше.
        await self._await_confirmation(chat_id, before_ids)
        return True

    async def _reply_with_button(
        self, chat_id: str, messages: list[ChatMessage], last: ChatMessage,
        quick: list[str], before_ids: set[str],
    ) -> bool:
        """Выбрать один из вариантов-кнопок через LLM и нажать его."""
        choice = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                "Переписка с работодателем (снизу — новее):\n"
                + self._transcript(messages)
                + "\n\nРаботодатель ждёт ответа кнопкой. Варианты: "
                + " | ".join(quick)
                + "\nВыбери ОДИН вариант и ответь РОВНО его текстом, без пояснений."
            ),
        )
        approved = await self._guard.allow(
            kind="кнопка в чат", context=last.text, proposed=choice
        )
        if not approved:
            return False
        try:
            await self._adapter.click_quick_reply(choice)
        except Exception:  # noqa: BLE001 — кнопку не сматчили: не зацикливаемся на ней
            logger.warning(
                "Чат {}: не нажал кнопку '{}' среди {} — пропускаю", chat_id, choice, quick
            )
            self._store.mark_message(last.id)
            return False
        self._store.mark_message(last.id)
        logger.info("✅ Ответил кнопкой в чате: {}", choice)
        await self._await_confirmation(chat_id, before_ids)
        return True

    async def _await_confirmation(self, chat_id: str, before_ids: set[str]) -> bool:
        """Ждём новое сообщение работодателя со словом «принят…» (ответы приняты)."""
        waited = 0
        while waited < _CONFIRM_TIMEOUT_S:
            await asyncio.sleep(_CONFIRM_POLL_S)
            waited += _CONFIRM_POLL_S
            try:
                msgs = await self._adapter.read_chat(chat_id)
            except Exception:  # noqa: BLE001
                continue
            for m in msgs:
                if m.author != "me" and m.id not in before_ids and "принят" in m.text.lower():
                    logger.info("Работодатель подтвердил приём: {}", m.text[:60])
                    return True
        logger.info("Подтверждение «приняты» не пришло за {}с — иду дальше", _CONFIRM_TIMEOUT_S)
        return False

    def _is_rejection(self, text: str) -> bool:
        """Отказ ли последнее сообщение работодателя.

        Двухступенчато: сначала дешёвый keyword-гейт (без совпадений — не отказ),
        затем подтверждение LLM (снижает ложные срабатывания на «к сожалению…»).
        """
        low = text.lower()
        if not any(marker in low for marker in _REJECT_MARKERS):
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
        except Exception:  # noqa: BLE001 — при сбое LLM не выходим из чата
            logger.exception("LLM-классификация отказа не удалась — считаю не отказом")
            return False
        return bool(verdict.get("rejection"))

    @staticmethod
    def _transcript(messages: list[ChatMessage], limit: int = 10) -> str:
        rows = []
        for m in messages[-limit:]:
            who = "Я" if m.author == "me" else "Работодатель"
            rows.append(f"{who}: {m.text}")
        return "\n".join(rows)
