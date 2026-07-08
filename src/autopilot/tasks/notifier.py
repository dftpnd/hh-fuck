"""Политика TG-уведомлений о позитивных исходах чата: решает ЧТО и КОГДА слать,
дедупит и форматирует. Транспорт (TelegramNotifier) и классификатор позитива —
снаружи (DI). Уведомление — чистый side-effect: маршрутизацию чата не меняет.
"""
from __future__ import annotations

from pathlib import Path

from loguru import logger

from ..notify import notifications_enabled
from ..store import Store
from . import chat_rules

# Deep-link на конкретный диалог. Если hh не открывает чат по id — сменить здесь
# на "https://hh.ru/chat" (список диалогов).
_CHAT_URL = "https://hh.ru/chat/{id}"
_QUOTE_MAX = 200


class OutcomeNotifier:
    def __init__(self, transport, store: Store, classifier, profile_name: str,
                 data_dir: Path) -> None:
        self._tx = transport
        self._store = store
        self._classifier = classifier
        self._profile = profile_name
        self._data_dir = data_dir

    async def consider_interview(self, entry, last) -> None:
        """Назначено собеседование (статус ячейки). Пинг один раз на чат."""
        if not notifications_enabled(self._data_dir):
            return
        await self._emit("interview", "Собеседование назначено", entry, last)

    async def consider_message(self, entry, last) -> None:
        """Последнее сообщение работодателя: контакты → пинг; иначе LLM-позитив → пинг."""
        if not notifications_enabled(self._data_dir):
            return
        if chat_rules.has_contacts(last.text):
            await self._emit("contacts", "Оставлены контакты", entry, last)
            return
        if self._classifier.is_positive(last.text):
            await self._emit("positive", "Позитивный ответ", entry, last)

    async def _emit(self, event: str, title: str, entry, last) -> None:
        """Отправить пинг с дедупом по (чат, событие). Метим только при успехе."""
        key = f"notify:{event}:{entry.id}"
        if self._store.message_seen(key):
            return
        try:
            ok = await self._tx.send(self._format(title, entry, last))
        except Exception:  # noqa: BLE001 — уведомление не должно ронять проход по чату
            logger.exception("Ошибка отправки уведомления {}", key)
            return
        if ok:
            self._store.mark_message(key)
            logger.info("🔔 Уведомление ({}) отправлено: {}", event, entry.employer or entry.id)

    def _format(self, title: str, entry, last) -> str:
        lines = [
            f"🔔 [{self._profile}] {title}",
            f"Работодатель: {entry.employer or '—'}",
            f"Вакансия: {entry.title or '—'}",
        ]
        if last is not None and last.author != "me" and (last.text or "").strip():
            quote = last.text.strip().replace("\n", " ")
            if len(quote) > _QUOTE_MAX:
                quote = quote[:_QUOTE_MAX] + "…"
            lines.append(f"«{quote}»")
        lines.append(f"→ {_CHAT_URL.format(id=entry.id)}")
        return "\n".join(lines)
