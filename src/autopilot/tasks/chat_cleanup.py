"""Массовая очистка списка диалогов (SRP: выйти из отказов и старых чатов).

Сам проход (скролл сверху вниз + выход из ячейки на месте) — в адаптере
leave_stale_chats; здесь — политика (что считать целью) и лог/dry-run.
"""
from __future__ import annotations

from loguru import logger

from ..site.base import SiteAdapter

# Выходим из чатов с отказом (любой давности) и из любых старше этого возраста.
_CLEANUP_MAX_AGE_DAYS = 30


class ChatCleaner:
    def __init__(self, adapter: SiteAdapter) -> None:
        self._adapter = adapter

    async def cleanup_stale(self, dry_run: bool = False) -> list:
        """Выйти из ВСЕХ чатов с отказом и старше _CLEANUP_MAX_AGE_DAYS. При dry_run —
        только показать план (один сбор списка), ничего не закрывая."""
        await self._adapter.open_chat()
        await self._adapter.set_unread_filter(False)  # очистке нужен ВЕСЬ список
        if dry_run:
            entries = await self._adapter.chat_list_entries()
            targets = [e for e in entries if self._is_target(e)]
            logger.info(
                "Очистка чатов [DRY-RUN]: всего {}, под выход {} (отказы + старше {}д)",
                len(entries), len(targets), _CLEANUP_MAX_AGE_DAYS,
            )
            for e in targets:
                reason = "отказ" if e.rejected else f"старше {_CLEANUP_MAX_AGE_DAYS}д"
                logger.info(
                    "  → [{}] {} | {} | {} ({})",
                    reason, e.employer or "?", (e.title or "?")[:45], e.when_text, e.id,
                )
            return targets

        logger.info("Очистка чатов: выхожу из отказов и старше {}д...", _CLEANUP_MAX_AGE_DAYS)
        res = await self._adapter.leave_stale_chats(_CLEANUP_MAX_AGE_DAYS)
        logger.info(
            "Очистка чатов завершена: вышел из {}, не удалось {}",
            res.get("left", 0), res.get("failed", 0),
        )
        return []

    @staticmethod
    def _is_target(entry) -> bool:
        return entry.rejected or entry.age_days > _CLEANUP_MAX_AGE_DAYS
