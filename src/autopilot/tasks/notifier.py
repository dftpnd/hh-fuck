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
# Цитата шлётся ЦЕЛИКОМ (обрезка мешала читать длинные ответы работодателя);
# потолок — только чтобы не упереться в лимит сообщения Telegram (4096).
_QUOTE_MAX = 3500


class OutcomeNotifier:
    def __init__(self, transport, store: Store, classifier, profile_name: str,
                 data_dir: Path, resume_url: str = "") -> None:
        self._tx = transport
        self._store = store
        self._classifier = classifier
        self._profile = profile_name
        self._data_dir = data_dir
        self._resume_url = (resume_url or "").strip()

    async def consider_interview(self, entry, last) -> None:
        """Назначено собеседование (статус ячейки). Пинг один раз на чат."""
        if not self._tx.enabled:
            return
        if not notifications_enabled(self._data_dir):
            return
        await self._emit("interview", "Собеседование назначено", entry, last)

    async def consider_message(self, entry, last) -> None:
        """Последнее сообщение работодателя: контакты → пинг; иначе LLM-позитив → пинг."""
        if not self._tx.enabled:
            return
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
        try:
            if self._store.message_seen(key):
                return
            message_id = await self._tx.send(self._format(title, entry, last))
            if message_id:
                self._store.mark_message(key)
                self._store.record_notify_target(message_id, self._profile, entry.id)
                logger.info("🔔 Уведомление ({}) отправлено: {}", event, entry.employer or entry.id)
        except Exception:  # noqa: BLE001 — уведомление не должно ронять проход по чату
            logger.exception("Ошибка отправки уведомления {}", key)
            return

    def _format(self, title: str, entry, last) -> str:
        lines = [
            f"🔔 [{self._profile}] {title}",
            f"Работодатель: {entry.employer or '—'}",
            f"Вакансия: {entry.title or '—'}",
        ]
        form_link = None
        if last is not None and last.author != "me" and (last.text or "").strip():
            quote = last.text.strip()
            if len(quote) > _QUOTE_MAX:
                quote = quote[:_QUOTE_MAX] + "…"
            lines.append(f"«{quote}»")
            form_link = chat_rules.find_form_link(last.text)
        if form_link:
            lines.append(f"📋 Нужно заполнить форму: {form_link}")
        vacancy_url = self._store.application_url(self._profile, entry.title or "")
        if vacancy_url:
            lines.append(f"Ссылка на вакансию: {vacancy_url}")
        if self._resume_url:
            lines.append(f"Моя анкета: {self._resume_url}")
        lines.append(f"→ {_CHAT_URL.format(id=entry.id)}")
        return "\n".join(lines)
