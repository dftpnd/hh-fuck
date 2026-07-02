"""Предохранители перед любым действием от лица пользователя.

dry_run          — ничего не отправлять, только логировать предложенный текст.
require_approval — спросить подтверждение в консоли перед отправкой.

Возвращает True, если действие можно выполнять.
"""
from __future__ import annotations

import asyncio

from loguru import logger


class ActionGuard:
    def __init__(self, dry_run: bool, require_approval: bool) -> None:
        self._dry_run = dry_run
        self._require_approval = require_approval

    async def allow(self, kind: str, context: str, proposed: str) -> bool:
        logger.info("[{}] предложенный текст:\n---\n{}\n---", kind, proposed)
        logger.debug("контекст: {}", context)

        if self._dry_run:
            logger.warning("DRY_RUN: отправка пропущена")
            return False

        if not self._require_approval:
            return True

        # блокирующий input() в отдельном потоке, чтобы не вешать asyncio-loop
        answer = await asyncio.to_thread(
            input, f"Отправить этот {kind}? [y/N]: "
        )
        return answer.strip().lower() in {"y", "yes", "д", "да"}
