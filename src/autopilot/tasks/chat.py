"""Контроллер обхода чатов (GRASP Controller): собирает свежие диалоги, маршрутизирует
каждый по правилам и делегирует специализированным сотрудникам.

Разделение ответственностей:
- chat_rules      — чистые предикаты (собес/человек/финал/2дня/форма/отказ-по-статусу);
- RejectionClassifier — отказ ли по тексту (keyword-гейт + LLM);
- DialogResponder — диалог-вопросник (текстовые ответы, ожидание следующего вопроса);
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


class ChatState:
    """Итог обработки чата. Хранится в БД строкой, агрегируется в chat_states() для лога."""

    IDLE = "idle"                # ждём хода работодателя / делать нечего
    ANSWERED = "answered"        # ответили боту-ассистенту
    LEFT = "left"                # вышли из чата (отказ)
    INTERVIEW = "interview"      # назначено собеседование — не вмешиваемся
    HUMAN = "human"              # пишет живой рекрутёр — ведёт пользователь сам
    FINAL = "final"              # бот завершил опрос
    FORM_DONE = "form_done"      # анкета заполнена/отправлена
    FORM_MANUAL = "form_manual"  # анкета заполнена, доделать вручную
    RETRY = "retry"              # временный сбой — НЕ кэшируем отпечаток, переоткроем


# «Что-то сделали» — для счётчика «обработано N» в логе прохода.
_ACTED_STATES = frozenset(
    {ChatState.ANSWERED, ChatState.LEFT, ChatState.FORM_DONE, ChatState.FORM_MANUAL}
)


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

        Дедуп двухуровневый:
          1) отпечаток ячейки `{when_text}|{status}` — если не менялся с прошлой обработки,
             чат пропускаем НЕ открывая (без read_chat и LLM). Меняется, когда работодатель
             пишет новое (сдвигается время/превью) → чат переоткрывается;
          2) message_seen(id последнего сообщения) — внутри _handle_chat, чтобы не отвечать
             дважды на одно и то же сообщение, если отпечаток сменился по другой причине."""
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
            if state != ChatState.RETRY:  # временные сбои не запоминаем — переоткроем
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
        """Маршрутизация одного открытого чата в ChatState. Порядок веток важен:
        терминальные исходы и форма проверяются РАНЬШЕ попытки ответить.

          пусто → idle
          отказ по метке ячейки            → выходим (LEFT)
          прислана Google-форма            → FormHandler
          последнее сообщение наше         → idle (ждём работодателя)
          статус «Собеседование»           → INTERVIEW
          отказ по тексту (keyword+LLM)    → выходим (LEFT)
          бот завершил опрос (looks_final) → FINAL
          это сообщение уже обрабатывали   → idle
          пишет живой рекрутёр             → HUMAN (ведёт пользователь)
          иначе                            → отвечаем текстом (ANSWERED/idle)
        """
        chat_id = entry.id
        messages = await self._adapter.read_chat(chat_id)
        if not messages:
            return ChatState.IDLE  # тред не прочёлся — переоткроем при смене отпечатка

        # Отказ по метке ячейки (красный «Отказ»/«Rejection») — надёжно, ловит и англ.
        if entry.rejected or chat_rules.status_is_rejection(entry.status):
            return await self._leave(chat_id, entry, "статус ячейки")

        # Форма-анкета — приоритетно (могут прислать даже в «Собеседовании»/от человека).
        form_url = chat_rules.find_form_url(messages)
        if form_url:
            return await self._forms.handle(chat_id, form_url)

        last = messages[-1]
        if last.author == "me":
            return ChatState.IDLE  # наш ход сделан — ждём работодателя
        if chat_rules.is_interview(entry.status):
            logger.info("Чат {}: собеседование — не отвечаю", entry.employer or chat_id)
            return ChatState.INTERVIEW
        if self._rejection.is_rejection(last.text):  # отказ по тексту: keyword-гейт + LLM
            return await self._leave(chat_id, entry, last.text[:50])
        if chat_rules.looks_final(last.text):
            self._store.mark_message(last.id)
            return ChatState.FINAL
        if self._store.message_seen(last.id):
            return ChatState.IDLE  # это сообщение уже обрабатывали (дедуп)
        # Отвечаем ТОЛЬКО ботам-ассистентам; живого рекрутёра ведёт пользователь сам.
        if chat_rules.is_human_sender(last.author_name):
            logger.info("Чат {}: пишет человек ({}) — не отвечаю автоматически", chat_id, last.author_name)
            self._store.mark_message(last.id)
            return ChatState.HUMAN
        answered = await self._dialog.respond(chat_id, messages)
        return ChatState.ANSWERED if answered else ChatState.IDLE

    async def _leave(self, chat_id: str, entry, reason: str) -> str:
        """Выйти из открытого чата (отказ). Возвращает LEFT или RETRY при сбое."""
        try:
            await self._adapter.leave_chat()
            logger.info("🚪 Отказ ({}) — вышел из чата: {}", reason, entry.employer or chat_id)
            return ChatState.LEFT
        except Exception:  # noqa: BLE001 — не удалось выйти: временный сбой, переоткроем
            logger.exception("Не удалось выйти из отказного чата {}", chat_id)
            return ChatState.RETRY
