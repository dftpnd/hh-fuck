"""Контроллер обхода чатов (GRASP Controller): собирает свежие диалоги, маршрутизирует
каждый по правилам и делегирует специализированным сотрудникам.

Разделение ответственностей:
- chat_rules      — чистые предикаты (собес/человек/финал/свежесть/форма/отказ-по-статусу);
- RejectionClassifier — отказ ли по тексту (keyword-гейт + LLM);
- MessageTriage   — отвечаем сами / нужен пользователь / молчим;
- DialogResponder — диалог-вопросник (текстовые ответы, ожидание следующего вопроса);
- FormHandler     — присланные Google-формы;
- ChatCleaner     — массовая очистка старых/отказных чатов.
Здесь — только оркестрация и кэш статусов (чтобы не открывать неизменившиеся чаты).
"""
from __future__ import annotations

from loguru import logger

from ..config import Prompts
from ..llm import QwenBrain
from ..pause import PauseGate
from ..site.base import SiteAdapter
from ..store import Store
from . import chat_rules
from .chat_cleanup import ChatCleaner
from .chat_dialog import DialogResponder
from .chat_reminder import StaleChatReminder
from .chat_state import ChatState  # noqa: F401 — реэкспорт: импортируется как tasks.chat.ChatState
from .chat_forms import FormHandler
from .guard import ActionGuard
from .rejection import RejectionClassifier
from .triage import ANSWERABLE, NEEDS_USER, MessageTriage

# Предохранитель на число просмотренных диалогов за проход (свежих обычно меньше).
_MAX_RECENT_CHATS = 100
# Предохранитель на число шагов прокрутки списка за проход.
_MAX_SCROLL_STEPS = 200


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
        pause_gate: PauseGate | None = None,
        notifier=None,
        profile: str = "fullstack",
        shot_dir=None,
    ) -> None:
        self._adapter = adapter
        self._store = store
        self._pause = pause_gate
        self._notify = notifier
        self._rejection = RejectionClassifier(brain)
        self._triage = MessageTriage(brain)
        self._dialog = DialogResponder(
            adapter, brain, store, guard, prompts, self._rejection, self._triage,
            self._pause, profile,
        )
        self._forms = FormHandler(
            adapter, brain, store, prompts, form_submit, cv_path, form_facts, profile,
            notifier=notifier, shot_dir=shot_dir,
        )
        self._cleaner = ChatCleaner(adapter)
        # Напоминалка о зависших чатах: только если есть куда слать.
        self._reminder = (
            StaleChatReminder(adapter, store, notifier) if notifier is not None else None
        )

    async def cleanup_stale(self, dry_run: bool = False) -> list:
        return await self._cleaner.cleanup_stale(dry_run)

    async def run_once(self) -> int:
        """Два инкрементальных прохода по списку диалогов. Возвращает число
        обработанных диалогов за оба прохода: 0 = чат разобран, фазе чата больше
        нечего делать (run_forever на этом завершает процесс — ход идёт дальше).

        1) фильтр «только непрочитанные» ВКЛ — СНАЧАЛА они: этим точно нужен ответ.
           БЕЗ отсечки по возрасту и БЕЗ дедупа по отпечатку — открываем и отвечаем на
           каждый непрочитанный (в т.ч. старее окна свежести), что упускал прежний проход.
        2) фильтр ВЫКЛ — весь список, свежие (≤FRESH_DAYS): ловит «прочитано, но не отвечено»
           (мы открывали чат, но работодатель дописал позже). Дедуп по отпечатку ячейки
           `{when}|{status}` — не менялся → пропуск без открытия.

        Список hh виртуализирован (ячейки выгружаются из DOM при прокрутке), поэтому
        обходим инкрементально: обработали видимые карточки → шаг прокрутки → снова.
        Повторных ответов не будет: _handle_chat дедупит по id последнего сообщения и по
        автору (наш ход → idle)."""
        await self._adapter.open_chat()

        # Проход 1: непрочитанные — в первую очередь.
        await self._adapter.set_unread_filter(True)
        try:
            seen1, acted1, _ = await self._sweep(skip_old=False, use_fingerprint=False)
        finally:
            await self._adapter.set_unread_filter(False)  # вернуть список к полному
        logger.info("Чат [непрочитанные]: просмотрено {}, обработано {} — "
                    "непрочитанные разобраны, возвращаюсь к обычному списку", seen1, acted1)

        # Проход 2: весь список в окне свежести — «прочитано, но не отвечено».
        seen2, acted2, skipped2 = await self._sweep(skip_old=True, use_fingerprint=True)
        logger.info("Чат [все ≤{}д]: просмотрено {}, обработано {}, без изменений {}",
                    chat_rules.FRESH_DAYS,
                    seen2, acted2, skipped2)

        # Проход 3: напоминания о диалогах, которые ждут ПОЛЬЗОВАТЕЛЯ уже несколько дней.
        # Чаты не открываются, LLM не тратится, в счётчик «обработано» НЕ идёт — иначе
        # фаза чата не завершится (её условие выхода — acted == 0).
        if self._reminder is not None:
            try:
                await self._reminder.run()
            except Exception:  # noqa: BLE001 — напоминалка не должна ронять проход
                logger.exception("Ошибка в проходе напоминаний")

        logger.info("Статусы БД: {}", self._store.chat_states())
        return acted1 + acted2

    async def _sweep(self, *, skip_old: bool, use_fingerprint: bool) -> tuple[int, int, int]:
        """Один инкрементальный проход по СЕЙЧАС отфильтрованному списку диалогов.

        skip_old — останавливаться, дойдя до чатов вне окна свежести (chat_rules.FRESH_DAYS).
        use_fingerprint — пропускать чаты без изменений отпечатка ячейки (оптимизация;
        для прохода по непрочитанным отключаем — там важно открыть каждый).
        Возвращает (просмотрено, обработано, пропущено_по_отпечатку)."""
        seen: set[str] = set()
        acted = skipped = 0
        no_progress = 0
        reached_old = False
        for _ in range(_MAX_SCROLL_STEPS):
            for e in await self._adapter.visible_chat_cells():
                if e.id in seen:
                    continue
                seen.add(e.id)
                if skip_old and not chat_rules.is_fresh(e.age_days):
                    reached_old = True  # ниже только чаты вне окна свежести
                    continue
                # Мягкая пауза: доработали предыдущий чат — встаём перед следующим.
                if self._pause is not None:
                    await self._pause.wait_if_paused()
                fp = f"{e.when_text}|{e.status}"
                if use_fingerprint and self._store.chat_fingerprint(e.id) == fp:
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
            # Дошли до старых или упёрлись в предохранитель — дальше целей нет.
            if reached_old or len(seen) >= _MAX_RECENT_CHATS:
                break
            # Цели в окне обработаны — прокручиваем на шаг; нет сдвига 3 раза → низ.
            if await self._adapter.scroll_chat_list():
                no_progress = 0
            elif (no_progress := no_progress + 1) >= 3:
                break
        return len(seen), acted, skipped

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
          оставлены контакты               → пинг в TG, HUMAN
          триаж: нужен пользователь        → пинг в TG, HUMAN
          триаж: отвечаем сами             → отвечаем текстом (ANSWERED/idle)
          триаж: ответа не ждут            → молчим (idle)

        Живой рекрутёр больше не стоп-кран: на его конкретный вопрос («готовы
        выполнить тестовое?», «какой грейд?») отвечаем так же, как боту-ассистенту.
        В TG уходит только то, где нужен сам пользователь — слоты, деньги, сроки,
        личный контакт, оффер, — плюс назначенное собеседование.
        """
        chat_id = entry.id
        messages = await self._adapter.read_chat(chat_id)
        if not messages:
            return ChatState.IDLE  # тред не прочёлся — переоткроем при смене отпечатка

        # Отказ по метке ячейки (красный «Отказ»/«Rejection») — надёжно, ловит и англ.
        if entry.rejected or chat_rules.status_is_rejection(entry.status):
            return await self._leave(chat_id, entry, "статус ячейки")

        # Форма-анкета — приоритетно (могут прислать даже в «Собеседовании»/от человека).
        form_url = chat_rules.find_form_link_in(messages)
        if form_url:
            return await self._forms.handle(chat_id, form_url, entry)

        last = messages[-1]
        if last.author == "me":
            return ChatState.IDLE  # наш ход сделан — ждём работодателя
        if chat_rules.is_interview(entry.status):
            logger.info("Чат {}: собеседование — не отвечаю", entry.employer or chat_id)
            if self._notify is not None:
                await self._notify.consider_interview(entry, last)
            return ChatState.INTERVIEW
        if self._rejection.is_rejection(last.text):  # отказ по тексту: keyword-гейт + LLM
            return await self._leave(chat_id, entry, last.text[:50])
        if chat_rules.looks_final(last.text):
            self._store.mark_message(last.id)
            return ChatState.FINAL
        if self._store.message_seen(last.id):
            return ChatState.IDLE  # это сообщение уже обрабатывали (дедуп по id)
        # Контакты для связи — сразу пользователю, без траты LLM на триаж.
        if chat_rules.has_contacts(last.text):
            return await self._to_user(chat_id, entry, last, "оставлены контакты")
        route = self._triage.classify(messages)
        if route == NEEDS_USER:
            return await self._to_user(chat_id, entry, last, "нужен ты")
        if route != ANSWERABLE:
            logger.info("Чат {}: ответа не ждут — молчу ({})", chat_id, last.text[:50])
            self._store.mark_message(last.id)
            return ChatState.IDLE
        # Переспрос уже отвеченного вопроса (новый id) НЕ отсекаем здесь: пусть уйдёт в
        # respond() — там дедуп от повторного текста + фолбэк на кнопку, если бот зациклился.
        answered = await self._dialog.respond(chat_id, messages)
        return ChatState.ANSWERED if answered else ChatState.IDLE

    async def _to_user(self, chat_id: str, entry, last, reason: str) -> str:
        """Отдать диалог пользователю: пинг в TG (если включён) и пометка сообщения."""
        if self._notify is not None:
            await self._notify.consider_message(entry, last)
        logger.info("Чат {}: {} — отдаю пользователю ({})", chat_id, reason, last.text[:50])
        self._store.mark_message(last.id)
        return ChatState.HUMAN

    async def _leave(self, chat_id: str, entry, reason: str) -> str:
        """Выйти из открытого чата (отказ). Возвращает LEFT или RETRY при сбое."""
        try:
            await self._adapter.leave_chat()
            logger.info("🚪 Отказ ({}) — вышел из чата: {}", reason, entry.employer or chat_id)
            return ChatState.LEFT
        except Exception:  # noqa: BLE001 — не удалось выйти: временный сбой, переоткроем
            logger.exception("Не удалось выйти из отказного чата {}", chat_id)
            return ChatState.RETRY
