"""Контроллер обхода чатов (GRASP Controller): собирает свежие диалоги, маршрутизирует
каждый по правилам и делегирует специализированным сотрудникам.

Разделение ответственностей:
- chat_rules      — чистые предикаты (собес/человек/финал/2дня/форма);
- RejectionClassifier — отказ ли (keyword + LLM);
- DialogResponder — диалог-вопросник (ответы/кнопки/ожидание);
- FormHandler     — присланные Google-формы;
- ChatCleaner     — массовая очистка старых/отказных чатов.
Здесь — только оркестрация и кэш статусов (чтобы не открывать неизменившиеся чаты).
"""
from __future__ import annotations

from loguru import logger

from ..config import Prompts
from ..llm import QwenBrain
from ..site.base import SiteAdapter
from ..store import Store
from . import chat_rules
from .chat_cleanup import ChatCleaner
from .chat_dialog import DialogResponder
from .chat_forms import FormHandler
from .guard import ActionGuard
from .rejection import RejectionClassifier

# Предохранитель на число открываемых диалогов за проход (свежих ≤2д обычно меньше).
_MAX_RECENT_CHATS = 100
# _RETRY — временный сбой: НЕ запоминаем отпечаток (переоткроем). _ACTED — «что-то сделали».
_RETRY = "retry"
_ACTED_STATES = frozenset({"answered", "left", "form_done", "form_manual"})


class ChatResponder:
    def __init__(
        self,
        adapter: SiteAdapter,
        brain: QwenBrain,
        store: Store,
        guard: ActionGuard,
        prompts: Prompts,
        form_submit: bool = False,
        cv_path=None,
        form_facts: str = "",
    ) -> None:
        self._adapter = adapter
        self._store = store
        self._rejection = RejectionClassifier(brain)
        self._dialog = DialogResponder(adapter, brain, store, guard, prompts, self._rejection)
        self._forms = FormHandler(adapter, brain, store, prompts, form_submit, cv_path, form_facts)
        self._cleaner = ChatCleaner(adapter)

    async def cleanup_stale(self, dry_run: bool = False) -> list:
        return await self._cleaner.cleanup_stale(dry_run)

    async def run_once(self) -> None:
        """Пройти по свежим (≤2д) диалогам и обработать те, где что-то изменилось.

        Свежие — вверху списка (recent_only останавливает скролл на чатах старше 2 дней).
        Отпечаток ячейки в БД: если не менялся с прошлой обработки — чат пропускаем НЕ
        открывая (без read_chat и LLM)."""
        await self._adapter.open_chat()
        entries = await self._adapter.chat_list_entries(recent_only=True)
        recent = [e for e in entries if chat_rules.within_2days(e.when_text)]
        logger.info("Собрано свежих карточек {}, из них ≤2д {}", len(entries), len(recent))

        acted = skipped = 0
        for e in recent[:_MAX_RECENT_CHATS]:
            fp = f"{e.when_text}|{e.status}"
            if self._store.chat_fingerprint(e.id) == fp:
                skipped += 1
                continue
            try:
                state = await self._handle_chat(e)
            except Exception:  # noqa: BLE001 — один диалог не должен ронять проход
                logger.exception("Ошибка в диалоге {}", e.id)
                continue
            if state != _RETRY:  # временные сбои не запоминаем — переоткроем
                self._store.set_chat_state(
                    e.id, state, fp, e.employer or "", (e.title or "")[:80]
                )
            if state in _ACTED_STATES:
                acted += 1
        logger.info(
            "Чат: свежих {}, обработано {}, без изменений {}. Статусы БД: {}",
            len(recent), acted, skipped, self._store.chat_states(),
        )

    async def _handle_chat(self, entry) -> str:
        """Маршрутизация одного чата → наш статус (idle|answered|left|interview|human|
        final|form_done|form_manual|retry)."""
        chat_id = entry.id
        messages = await self._adapter.read_chat(chat_id)
        if not messages:
            logger.debug("Чат {}: read_chat вернул пусто → idle", chat_id)
            return "idle"
        # ОТКАЗ по статусу ячейки (красная метка «Отказ»/«Rejection») — выходим сразу,
        # не разбирая текст: ловит и англоязычные отказы. Терминально, раньше формы/ответов.
        if entry.rejected or chat_rules.status_is_rejection(entry.status):
            try:
                await self._adapter.leave_chat()
                logger.info("🚪 Отказ (статус ячейки) — вышел из чата: {}", entry.employer or chat_id)
                return "left"
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось выйти из отказного чата {}", chat_id)
                return _RETRY
        # ФОРМА — приоритетно и независимо от статуса/автора: даже в чатах «Собеседование»
        # или от живого рекрутёра могут прислать гугл-форму.
        form_url = chat_rules.find_form_url(messages)
        if form_url:
            return await self._forms.handle(chat_id, form_url)
        last = messages[-1]
        # Диагностика немых idle-веток (в файловый лог): по одному прогону видно, ПОЧЕМУ
        # чат с висящим вопросом бота не получил ответа (какой DOM-флаг решил исход).
        logger.debug(
            "Чат {}: последнее сообщение author={} recent={} name={!r} text={!r}",
            chat_id, last.author, last.recent, last.author_name, (last.text or "")[:60],
        )
        if last.author == "me":
            logger.debug("Чат {}: последнее — наше → idle (ждём хода работодателя)", chat_id)
            return "idle"  # ждём хода работодателя
        if chat_rules.is_interview(entry.status):
            logger.info("Чат {}: назначено собеседование — не отвечаю", entry.employer or chat_id)
            return "interview"
        if self._rejection.is_rejection(last.text):
            try:
                await self._adapter.leave_chat()
                logger.info("🚪 Отказ — вышел из чата: {}", last.text[:60])
                return "left"
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось выйти из чата после отказа {}", chat_id)
                return _RETRY
        if chat_rules.looks_final(last.text):
            self._store.mark_message(last.id)
            return "final"
        if self._store.message_seen(last.id):
            logger.debug("Чат {}: сообщение {} уже обработано → idle", chat_id, last.id)
            return "idle"  # уже обработано
        # ВАЖНО: свежесть проверяем ТОЛЬКО на уровне списка (within_2days по времени
        # ячейки — оно всегда отрисовано). Раньше здесь стоял гейт `if not last.recent`,
        # но per-message recent берётся из дата-разделителя чата, который дорисовывается
        # ПОЗЖЕ пузырей: read_chat часто читал тред без разделителя → recent=False у всех
        # → живой вопрос уходил в idle и НАВСЕГДА застревал в кэше отпечатков. Гейт убран.
        # Отвечаем ТОЛЬКО ботам-«ИИ-помощникам»; живого рекрутёра ведёт пользователь сам.
        if chat_rules.is_human_sender(last.author_name):
            logger.info(
                "Чат {}: сообщение от человека ({}) — не отвечаю автоматически",
                chat_id, last.author_name,
            )
            self._store.mark_message(last.id)
            return "human"
        answered = await self._dialog.respond(chat_id, messages)
        return "answered" if answered else "idle"
