"""Политика TG-уведомлений: решает ЧТО и КОГДА слать, дедупит и форматирует.
Транспорт (TelegramNotifier) — снаружи (DI). Уведомление — чистый side-effect:
маршрутизацию чата не меняет.

Кого звать, решает не этот модуль: пинг шлётся, только когда триаж сказал, что
нужен сам пользователь (или назначено собеседование). Здесь — лишь тумблер,
дедуп по (чат, событие) и текст сообщения.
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
# Окно повтора напоминания о зависшем чате (дни). Номер окна входит в ключ дедупа,
# поэтому напоминание само пере-взводится раз в столько дней.
REMIND_WINDOW_DAYS = 2
# Цитата шлётся ЦЕЛИКОМ (обрезка мешала читать длинные ответы работодателя);
# потолок — только чтобы не упереться в лимит сообщения Telegram (4096).
_QUOTE_MAX = 3500


class OutcomeNotifier:
    def __init__(self, transport, store: Store, profile_name: str,
                 data_dir: Path, resume_url: str = "") -> None:
        self._tx = transport
        self._store = store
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
        """Сообщение, которое сами не отвечаем: нужен пользователь. Контакты в тексте
        показываем отдельным заголовком — по нему сразу видно, что делать."""
        if not self._tx.enabled:
            return
        if not notifications_enabled(self._data_dir):
            return
        if chat_rules.has_contacts(last.text):
            await self._emit("contacts", "Оставлены контакты", entry, last)
            return
        await self._emit("attention", "Нужен твой ответ", entry, last)

    async def consider_stale(self, entry, days: int) -> bool:
        """Диалог ждёт ответа пользователя уже `days` дней. Повторяется раз в окно
        REMIND_WINDOW_DAYS: событие несёт номер окна, поэтому дедуп сам пере-взводится.
        Возвращает True, если напоминание ушло."""
        if not self._tx.enabled or not notifications_enabled(self._data_dir):
            return False
        body = self._stale_body(entry, days)
        return await self._deliver(f"stale:{days // REMIND_WINDOW_DAYS}", entry,
                                   lambda: self._tx.send(body))

    def _stale_body(self, entry, days: int) -> str:
        lines = [
            f"⏳ [{self._profile}] Висит без ответа {days} дн.",
            f"Работодатель: {entry.employer or '—'}",
            f"Вакансия: {entry.title or '—'}",
        ]
        preview = (entry.status or "").strip()
        if preview:
            lines.append(f"«{preview[:_QUOTE_MAX]}»")
        lines.append(f"→ {_CHAT_URL.format(id=entry.id)}")
        return "\n".join(lines)

    async def notify_form_submitted(self, entry, form_url: str, filled: int) -> None:
        """Форма реально отправлена — короткий пинг пользователю."""
        if not self._tx.enabled or not notifications_enabled(self._data_dir):
            return
        body = self._form_body("✅ Анкета отправлена", entry, form_url,
                               f"Заполнено полей: {filled}")
        await self._emit_text("form_ok", entry, body)

    async def notify_form_stuck(self, entry, form_url: str, reason: str, shot: str) -> None:
        """Агент упёрся в тупик — скриншот и причина, доделывать вручную."""
        if not self._tx.enabled or not notifications_enabled(self._data_dir):
            return
        body = self._form_body("⚠️ Анкету нужно доделать вручную", entry, form_url, reason)

        async def send() -> int | None:
            if shot and Path(shot).exists():
                message_id = await self._tx.send_photo(shot, body)
                if message_id:
                    return message_id
                # Скриншот длинной карьерной страницы легко перевалит за лимит
                # Telegram в 10 МБ. Молча потерять «доделай руками» нельзя: чат уже
                # помечен обработанным и второй попытки не будет — шлём текстом.
                logger.warning("Скриншот {} не ушёл в Telegram — отправляю текстом", shot)
            return await self._tx.send(body)

        await self._deliver("form_stuck", entry, send)

    async def _emit_text(self, event: str, entry, body: str) -> None:
        await self._deliver(event, entry, lambda: self._tx.send(body))

    async def _deliver(self, event: str, entry, send) -> bool:
        """Общий сценарий доставки: дедуп по (чат, событие) → отправка → отметка →
        лог. `send` — корутина-фабрика без аргументов, делающая сам вызов транспорта.
        Возвращает True, только если сообщение реально ушло."""
        key = f"notify:{event}:{entry.id}"
        try:
            if self._store.message_seen(key):
                return False
            message_id = await send()
            if message_id:
                self._store.mark_message(key)
                self._store.record_notify_target(message_id, self._profile, entry.id)
                logger.info("🔔 Уведомление ({}) отправлено: {}", event,
                            entry.employer or entry.id)
                return True
        except Exception:  # noqa: BLE001 — уведомление не должно ронять проход по чату
            logger.exception("Ошибка отправки уведомления {}", key)
        return False

    def _form_body(self, title: str, entry, form_url: str, tail: str) -> str:
        lines = [
            f"🔔 [{self._profile}] {title}",
            f"Работодатель: {entry.employer or '—'}",
            f"Вакансия: {entry.title or '—'}",
            f"Форма: {form_url}",
        ]
        if tail:
            lines.append(tail)
        lines.append(f"→ {_CHAT_URL.format(id=entry.id)}")
        return "\n".join(lines)

    async def _emit(self, event: str, title: str, entry, last) -> None:
        """Отправить пинг с дедупом по (чат, событие). Метим только при успехе."""
        await self._deliver(event, entry, lambda: self._tx.send(self._format(title, entry, last)))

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
