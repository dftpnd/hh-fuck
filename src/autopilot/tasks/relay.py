from __future__ import annotations

from loguru import logger

from ..store import Store


class ReplyRelay:
    def __init__(self, transport, store: Store) -> None:
        self._tx = transport
        self._store = store

    async def poll_and_enqueue(self) -> int:
        offset = self._store.tg_offset()
        try:
            updates = await self._tx.get_updates(offset)
        except Exception:  # noqa: BLE001 — опрос ТГ не должен ронять чат-проход
            logger.exception("getUpdates не удался — пропускаю виток опроса")
            return 0
        enqueued = 0
        max_uid = offset - 1
        for u in updates:
            uid = u.get("update_id")
            if uid is None:
                continue
            if uid > max_uid:
                max_uid = uid
            msg = u.get("message") or {}
            reply_to = (msg.get("reply_to_message") or {}).get("message_id")
            text = (msg.get("text") or "").strip()
            if reply_to is None or not text:
                continue
            target = self._store.notify_target(reply_to)
            if target is None:
                continue
            profile, chat_id = target
            if self._store.enqueue_reply(uid, profile, chat_id, text):
                enqueued += 1
                logger.info("📥 Ответ из ТГ в очередь: профиль {}, чат {}", profile, chat_id)
        if updates:
            self._store.set_tg_offset(max_uid + 1)
        return enqueued
