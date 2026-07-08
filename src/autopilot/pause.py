"""Мягкая пауза автопилота.

В отличие от жёсткой паузы (виджет мог бы заморозить процесс через SIGSTOP — но тогда
он застынет на полушаге, посреди отправки отклика или заполнения формы), мягкая пауза —
это флаг, который автопилот проверяет на ГРАНИЦАХ единиц работы: доделывает текущую
вакансию/чат и встаёт ПЕРЕД следующим, ничего не бросая незавершённым.

Управление сигналами (их шлёт виджет, зная нужное состояние — идемпотентно):
  * SIGUSR1 — встать на паузу;
  * SIGUSR2 — снять паузу.
"""
from __future__ import annotations

import asyncio

from loguru import logger


class PauseGate:
    """Ворота мягкой паузы: открыты (работаем) или закрыты (ждём снятия паузы).

    Внутри — `asyncio.Event`: `set` = работаем, `clear` = на паузе. `wait_if_paused()`
    мгновенно возвращается, когда не на паузе, и блокирует, пока паузу не снимут.
    """

    def __init__(self) -> None:
        self._running = asyncio.Event()
        self._running.set()  # по умолчанию не на паузе

    @property
    def paused(self) -> bool:
        return not self._running.is_set()

    def pause(self) -> None:
        """Запросить паузу (SIGUSR1). Автопилот встанет на ближайшей границе шага."""
        if self._running.is_set():
            logger.info("⏸ Мягкая пауза запрошена — доработаю текущий шаг и встану до следующего")
            self._running.clear()

    def resume(self) -> None:
        """Снять паузу (SIGUSR2)."""
        if not self._running.is_set():
            logger.info("▶ Пауза снята — продолжаю")
            self._running.set()

    async def wait_if_paused(self) -> None:
        """Точка проверки на границе шага: блокирует, пока стоит пауза."""
        if not self._running.is_set():
            logger.info("⏸ На паузе — жду сигнала продолжения (SIGUSR2)")
            await self._running.wait()
