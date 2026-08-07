"""Напоминание о диалогах, которые ждут ответа ПОЛЬЗОВАТЕЛЯ уже несколько дней.

Пинг «нужен ты» уходит один раз на (чат, событие) — пропустил его, и чат замолкает
навсегда. Этот проход возвращается к таким диалогам: раз в два дня, пока чат не протух.

Дёшево: чаты НЕ открываются и LLM не тратится. Список ячеек даёт возраст и превью, а
кто ходит следующим — известно из нашего же статуса чата в БД.
"""
from __future__ import annotations

from loguru import logger

from ..store import Store
from .chat_state import ChatState
from .notifier import REMIND_WINDOW_DAYS

# Первое напоминание — на 2-й день молчания, дальше раз в окно (см. REMIND_WINDOW_DAYS).
REMIND_AFTER_DAYS = REMIND_WINDOW_DAYS
# После этого срока чат считаем протухшим и больше не напоминаем.
STOP_AFTER_DAYS = 14
# Статусы, означающие «мяч на стороне пользователя»: бот тут больше не ходит.
STALE_STATES = frozenset({ChatState.HUMAN, ChatState.INTERVIEW, ChatState.FORM_MANUAL})


class StaleChatReminder:
    def __init__(self, adapter, store: Store, notifier) -> None:
        self._adapter = adapter
        self._store = store
        self._notify = notifier

    async def run(self) -> int:
        """Пройти весь список диалогов и напомнить о зависших. Возвращает число
        отправленных напоминаний (для лога — НЕ для счётчика «обработано»)."""
        entries = await self._adapter.chat_list_entries(recent_only=False)
        sent = 0
        for entry in entries:
            if not self._is_stale(entry):
                continue
            if await self._notify.consider_stale(entry, entry.age_days):
                sent += 1
                logger.info("⏳ Напомнил: {} висит без ответа {} дн.",
                            entry.employer or entry.id, entry.age_days)
        if sent:
            logger.info("Напоминаний о зависших чатах отправлено: {}", sent)
        return sent

    def _is_stale(self, entry) -> bool:
        age = entry.age_days
        if age is None or not REMIND_AFTER_DAYS <= age <= STOP_AFTER_DAYS:
            return False
        if entry.rejected:
            return False  # отказной чат ответа не ждёт (его закрывает cleanup)
        return self._store.chat_state(entry.id) in STALE_STATES
