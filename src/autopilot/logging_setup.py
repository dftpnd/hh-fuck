"""Настройка логирования (loguru)."""
from __future__ import annotations

import sys
from pathlib import Path

from loguru import logger


def setup_logging(level: str = "INFO", log_dir: Path = Path("./data/logs")) -> None:
    logger.remove()
    # Консоль (stderr) — как раньше, с цветом.
    logger.add(
        sys.stderr,
        level=level,
        format="<green>{time:HH:mm:ss}</green> | <level>{level: <7}</level> | "
        "<cyan>{name}</cyan> - <level>{message}</level>",
    )
    # Файл — чтобы ошибки не терялись после закрытия консоли. Пишем на уровне
    # DEBUG независимо от консоли, с ротацией и сжатием старых логов.
    log_dir.mkdir(parents=True, exist_ok=True)
    logger.add(
        log_dir / "autopilot_{time:YYYY-MM-DD}.log",
        level="DEBUG",
        rotation="20 MB",
        retention="14 days",
        compression="zip",
        encoding="utf-8",
        backtrace=True,  # полный стек для logger.exception(...)
        diagnose=True,   # значения переменных в трейсбеке (локальная отладка)
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <7} | {name}:{function}:{line} - {message}",
    )
    # Структурированный JSONL — «всё» в машинночитаемом виде для поиска через jq
    # (по уровню/событию/вакансии). serialize=True кладёт одну json-строку на запись.
    logger.add(
        log_dir / "autopilot_{time:YYYY-MM-DD}.jsonl",
        level="DEBUG",
        rotation="20 MB",
        retention="14 days",
        compression="zip",
        encoding="utf-8",
        serialize=True,
    )
