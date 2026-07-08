"""Telegram-транспорт для уведомлений о позитивных исходах чата + флаг тумблера.

Транспорт ничего не знает про hh/чаты — только шлёт текст. Флаг вкл/выкл живёт в
`data/notify.json` (пишет виджет здоровья, читает автопилот); нет файла → включено.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
from loguru import logger

_TIMEOUT_S = 10.0


class TelegramNotifier:
    def __init__(self, token: str, chat_id: str) -> None:
        self._token = (token or "").strip()
        self._chat_id = str(chat_id or "").strip()

    @property
    def enabled(self) -> bool:
        """Есть и токен, и адресат — иначе уведомления просто выключены."""
        return bool(self._token and self._chat_id)

    async def send(self, text: str) -> bool:
        """Отправить сообщение боту. Возвращает True при успехе. Никогда не бросает."""
        if not self.enabled:
            return False
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "disable_web_page_preview": False,
        }
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
                resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                return True
            logger.warning("Telegram sendMessage {}: {}", resp.status_code, resp.text[:200])
            return False
        except Exception:  # noqa: BLE001 — уведомление не должно ронять проход
            logger.exception("Не удалось отправить Telegram-уведомление")
            return False


def _flag_path(data_dir: Path) -> Path:
    return Path(data_dir) / "notify.json"


def notifications_enabled(data_dir: Path) -> bool:
    """Включены ли уведомления (общий тумблер). Нет файла/битый JSON → включено."""
    try:
        data = json.loads(_flag_path(data_dir).read_text(encoding="utf-8"))
        return bool(data.get("enabled", True))
    except FileNotFoundError:
        return True
    except Exception:  # noqa: BLE001 — битый файл не должен выключать уведомления
        return True


def set_notifications_enabled(data_dir: Path, value: bool) -> None:
    """Записать состояние тумблера в `data/notify.json`."""
    path = _flag_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"enabled": bool(value)}), encoding="utf-8")
