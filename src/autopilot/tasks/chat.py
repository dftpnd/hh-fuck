"""Задача: отвечать в чатах с работодателями.

Логика без опоры на фильтр «непрочитанные» (прочитано ≠ отвечено): проходим
диалоги и отвечаем там, где ПОСЛЕДНЕЕ сообщение — от работодателя (значит мы ещё
не ответили). Дедуп по id последнего сообщения, чтобы не отвечать дважды.
"""
from __future__ import annotations

import asyncio
import re

from loguru import logger

from ..config import Prompts
from ..llm import QwenBrain
from ..site.base import ChatMessage, SiteAdapter
from ..store import Store
from .guard import ActionGuard

# Предохранитель на число открываемых диалогов за проход (свежих ≤2д обычно меньше).
_MAX_RECENT_CHATS = 100


def _within_2days(when_text: str) -> bool:
    """Активность за последние 2 дня по времени ячейки списка: «HH:MM»=сегодня, «вчера».
    Старее (день недели «вт»/«пн» или дата «24.06») — не берём."""
    w = (when_text or "").strip().lower()
    return ":" in w or w == "вчера"


def _is_interview(status: str) -> bool:
    """Статус ячейки = метка «Собеседование» (назначено собеседование → не отвечаем).

    ТОЧНОЕ совпадение с меткой, а не «содержит»: иначе можно ошибочно пропустить
    реальное сообщение работодателя, где просто упомянуто слово «собеседование»
    (тогда человек остался бы без ответа)."""
    return (status or "").strip().lower() == "собеседование"


# Имена, означающие бота-помощника (а не живого рекрутёра) — таким отвечаем.
_BOT_NAME_MARKERS = ("ии-помощник", "ии помощник", "помощник", "ассистент", "бот")


def _is_human_sender(name: str) -> bool:
    """Сообщение от ЖИВОГО рекрутёра (есть человеческое имя-автор), а не от бота.

    Отвечаем только ботам-«ИИ-помощникам»: у их сообщений имя автора пустое или
    содержит «ИИ-помощник»/«ассистент»/«бот». Если стоит человеческое имя
    (напр. «Екатерина») — не отвечаем автоматически, диалог ведёт пользователь сам.
    """
    n = (name or "").strip().lower()
    if not n:
        return False  # без имени-автора = автоматическое сообщение бота
    return not any(mk in n for mk in _BOT_NAME_MARKERS)


# Диалог-вопросник: отвечаем боту, пока он задаёт новые вопросы, и лишь потом идём
# дальше. Ждём следующий ход бота до _WAIT_REPLY_TIMEOUT_S; максимум ходов за проход.
_WAIT_REPLY_TIMEOUT_S = 25  # ждём следующий вопрос бота недолго — иначе «подвисает»
_WAIT_REPLY_POLL_S = 3
_MAX_QA_TURNS = 8
# Метка от LLM: «отвечать не на что» (нет вопроса). Тогда бот молчит и идёт дальше.
_NO_REPLY = "НЕ_ОТВЕЧАТЬ"

# Ссылка на Google-форму в сообщении работодателя (иногда просят заполнить анкету).
_FORM_URL_RE = re.compile(r"https?://(?:forms\.gle/\S+|docs\.google\.com/forms/\S+)")
# Токен LLM «нет данных для поля» → оставить поле пустым, ничего не выдумывать.
_FORM_SKIP = "ПРОПУСТИТЬ"

# Наши статусы чата (пишутся в БД). _RETRY — временный сбой: НЕ запоминаем отпечаток,
# чтобы в следующий проход открыть чат заново. _ACTED — статусы «что-то сделали».
_RETRY = "retry"
_ACTED_STATES = frozenset({"answered", "left", "form_done", "form_manual"})


def _find_form_url(messages: list[ChatMessage]) -> str | None:
    """Последняя ссылка на Google-форму в сообщениях работодателя (не наших)."""
    found = None
    for m in messages:
        if m.author == "me":
            continue
        mm = _FORM_URL_RE.search(m.text or "")
        if mm:
            found = mm.group(0).rstrip(").,;")
    return found
# Фразы бота-работодателя, означающие, что вопросы закончились (отвечать больше не надо).
_FINAL_MARKERS = (
    "ответы приняты", "ответ принят", "ваши ответы",
    "передал работодателю", "передан работодателю", "переданы работодателю",
    "спасибо за ответы", "спасибо за ваши ответы",
    "благодарим за ответы", "благодарю за ответы",
    "ответы отправлены", "отправлены работодателю", "отправил работодателю",
    "ожидайте ответа", "ожидайте решения", "рассмотрим", "с вами свяжутся",
    # финалы ИИ-помощника hh (варианты формулировок):
    # «…Представитель работодателя ознакомится… продолжит обсуждение с вами лично.»
    # «…Я передам её представителю работодателя… он продолжит с вами общение…»
    "представитель работодателя", "представителю работодателя",
    "ознакомится с вашим резюме", "передам её представителю", "передам представителю",
    "продолжит обсуждение", "обсуждение с вами лично",
    "продолжит с вами общение", "продолжит общение", "спасибо за информацию",
    "моя часть работы завершена", "резюме передано", "продолжит с вами общение напрямую",
)


def _looks_final(text: str) -> bool:
    """Сообщение бота означает завершение опроса (вопросов больше нет)."""
    low = (text or "").lower()
    return any(mk in low for mk in _FINAL_MARKERS)

# Очистка списка диалогов: выходим из чатов с отказом (любой давности) и из любых
# чатов старше этого возраста (независимо от статуса). 30 дней = ~1 месяц.
# Сам проход (скролл сверху вниз + выход на месте) — в адаптере leave_stale_chats.
_CLEANUP_MAX_AGE_DAYS = 30

# Маркеры отказа: НЕОБХОДИМОЕ условие (гейт перед LLM). Точность важнее полноты —
# выход из чата необратим, поэтому лучше пропустить нестандартную формулировку,
# чем ошибочно покинуть живой диалог. Итоговое решение подтверждает LLM.
_REJECT_MARKERS = (
    "отказ",
    "к сожалению",
    "отклон",  # отклонена/отклонили/отклонён
    "не готовы предложить",
    "не подош",  # не подошли/не подошла кандидатура
    "не подходит",
    "не подходите",
    "выбрали другого",
    "выбор пал",
    "вакансия закрыта",
    "позиция закрыта",
    "не будем продолжать",
    "приняли решение отказ",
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
    ) -> None:
        self._adapter = adapter
        self._brain = brain
        self._store = store
        self._guard = guard
        self._prompts = prompts
        # Отправлять ли заполненную Google-форму (в dry-run — только заполнять).
        self._form_submit = form_submit
        # Путь к резюме для загрузки в поле файла анкеты (если файл существует).
        self._cv_path = cv_path

    async def run_once(self) -> None:
        """Пройти по всем диалогам за последние 2 дня и ответить тем, кто ждёт ответа.

        Свежие диалоги — вверху списка; берём только те, где активность за 2 дня.
        Статус «Собеседование» больше НЕ пропускаем сразу — сначала проверяем, нет ли
        в чате ссылки на форму для заполнения (её надо заполнить даже при собеседовании).
        """
        await self._adapter.open_chat()
        # recent_only: скролл списка останавливается на чатах старше 2 дней — не крутим
        # весь список из сотен диалогов, берём только свежие (они вверху).
        entries = await self._adapter.chat_list_entries(recent_only=True)
        recent = [e for e in entries if _within_2days(e.when_text)]
        logger.info("Собрано свежих карточек {}, из них ≤2д {}", len(entries), len(recent))

        acted = skipped = 0
        for e in recent[:_MAX_RECENT_CHATS]:
            # Отпечаток состояния ячейки. Если он не менялся с прошлой обработки —
            # ничего нового, пропускаем чат НЕ открывая (без read_chat и LLM).
            fp = f"{e.when_text}|{e.status}"
            if self._store.chat_fingerprint(e.id) == fp:
                skipped += 1
                continue
            try:
                state = await self._handle_chat(e)
            except Exception:  # noqa: BLE001 — один диалог не должен ронять проход
                logger.exception("Ошибка в диалоге {}", e.id)
                continue
            # Запоминаем статус+отпечаток (кроме временных сбоев — их переоткроем).
            if state != _RETRY:
                self._store.set_chat_state(
                    e.id, state, fp, e.employer or "", (e.title or "")[:80]
                )
            if state in _ACTED_STATES:
                acted += 1
        logger.info(
            "Чат: свежих {}, обработано {}, без изменений {}. Статусы БД: {}",
            len(recent), acted, skipped, self._store.chat_states(),
        )

    def _cleanup_targets(self, entries: list, skip: set) -> list:
        """Кандидаты на выход: отказ (любой давности) ИЛИ старше порога. Кроме skip."""
        return [
            e for e in entries
            if (e.rejected or e.age_days > _CLEANUP_MAX_AGE_DAYS) and e.id not in skip
        ]

    async def cleanup_stale(self, dry_run: bool = False) -> list:
        """Вычистить историю: выйти из ВСЕХ чатов с отказом (любой давности) и старше
        _CLEANUP_MAX_AGE_DAYS — остаются только переписки за последний месяц.

        Повторяет раунды, пока не останется целей: за один проход список мог
        собраться не полностью (ленивая подгрузка) или часть выходов не удалась —
        следующий раунд их добирает. Чаты, из которых выйти не получилось,
        запоминаются и больше не пробуются (иначе цикл никогда не сойдётся).
        Статус/дата берутся прямо из списка, без открытия каждого чата.
        При dry_run — один проход, только лог плана.
        """
        await self._adapter.open_chat()

        if dry_run:
            entries = await self._adapter.chat_list_entries()
            targets = self._cleanup_targets(entries, set())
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

        # Проход сверху вниз с выходом на месте (без прыжков наверх и повторного поиска
        # каждой ячейки — иначе на списке в сотни диалогов это O(n²) и «зацикливание»).
        logger.info("Очистка чатов: выхожу из отказов и старше {}д...", _CLEANUP_MAX_AGE_DAYS)
        res = await self._adapter.leave_stale_chats(_CLEANUP_MAX_AGE_DAYS)
        logger.info(
            "Очистка чатов завершена: вышел из {}, не удалось {}",
            res.get("left", 0), res.get("failed", 0),
        )
        return []

    async def _handle_chat(self, entry) -> str:
        """Обработать один чат и вернуть НАШ статус (см. _RETRY/_ACTED_STATES)."""
        chat_id = entry.id
        messages = await self._adapter.read_chat(chat_id)
        if not messages:
            return "idle"
        # ФОРМА для заполнения — приоритетно и независимо от статуса/автора: даже в
        # чатах «Собеседование» или от живого рекрутёра могут прислать гугл-форму.
        form_url = _find_form_url(messages)
        if form_url:
            return await self._handle_form(chat_id, form_url)
        last = messages[-1]
        # Реагируем, только если последнее сообщение — от работодателя (не наше).
        if last.author == "me":
            return "idle"
        # Назначено собеседование (и формы нет) — в чат не отвечаем.
        if _is_interview(entry.status):
            logger.info("Чат {}: назначено собеседование — не отвечаю", entry.employer or chat_id)
            return "interview"
        # Отказ → выходим из чата. При неудаче — _RETRY (переоткроем в след. проход).
        if self._is_rejection(last.text):
            try:
                await self._adapter.leave_chat()
                logger.info("🚪 Отказ — вышел из чата: {}", last.text[:60])
                return "left"
            except Exception:  # noqa: BLE001
                logger.exception("Не удалось выйти из чата после отказа {}", chat_id)
                return _RETRY
        # Бот уже завершил опрос («ответы приняты» и т.п.) — отвечать не на что.
        if _looks_final(last.text):
            self._store.mark_message(last.id)
            return "final"
        if self._store.message_seen(last.id):
            return "idle"  # это сообщение уже обработано
        # Отвечаем на сообщения за последние 2 дня (сегодня/вчера).
        if not last.recent:
            return "idle"
        # Отвечаем ТОЛЬКО ботам-«ИИ-помощникам». Если написал живой рекрутёр (есть имя) —
        # не отвечаем автоматически, диалог ведёт пользователь сам.
        if _is_human_sender(last.author_name):
            logger.info(
                "Чат {}: сообщение от человека ({}) — не отвечаю автоматически",
                chat_id, last.author_name,
            )
            self._store.mark_message(last.id)
            return "human"

        # Диалог-вопросник: бот задаёт вопросы по очереди. Отвечаем, ждём следующий
        # вопрос, снова отвечаем — ПОКА вопросы не закончатся, и лишь потом идём дальше.
        answered_any = False
        seen_ids = {m.id for m in messages}
        for _ in range(_MAX_QA_TURNS):
            if not await self._answer_once(chat_id, messages, last):
                break
            answered_any = True
            self._store.mark_message(last.id)
            # Ждём следующий ход бота. Нет нового сообщения → вопросы кончились.
            new_msgs = await self._wait_employer_message(chat_id, seen_ids)
            if not new_msgs:
                break
            messages = new_msgs
            last = messages[-1]
            seen_ids = {m.id for m in messages}
            if self._is_rejection(last.text):
                try:
                    await self._adapter.leave_chat()
                    logger.info("🚪 Отказ по ходу опроса — вышел: {}", last.text[:60])
                except Exception:  # noqa: BLE001
                    logger.exception("Не удалось выйти из чата {}", chat_id)
                break
            if _looks_final(last.text):
                self._store.mark_message(last.id)
                logger.info("Бот завершил опрос: {}", last.text[:60])
                break
            if _is_human_sender(last.author_name):
                logger.info("По ходу опроса написал человек ({}) — дальше сам", last.author_name)
                break
        return "answered" if answered_any else "idle"

    async def _handle_form(self, chat_id: str, form_url: str) -> str:
        """Заполнить (и, если разрешено, отправить) присланную гугл-форму. Один раз на чат."""
        key = f"form:{chat_id}"
        if self._store.message_seen(key):
            return "form_done"  # эту форму в этом чате уже обрабатывали
        logger.info("📝 Чат {}: нашёл форму {} — заполняю", chat_id, form_url)
        res = await self._adapter.fill_form(
            form_url, self._form_answer, self._form_submit, self._cv_path
        )
        status = (res or {}).get("status")
        if status in ("submitted", "filled"):
            self._store.mark_message(key)
            logger.info(
                "📝 Форма в чате {}: {} (полей {})", chat_id, status, (res or {}).get("filled", 0)
            )
            return "form_done"
        if status == "needs_file":
            # текст заполнили, но есть загрузка файла (CV) — доделать вручную.
            self._store.mark_message(key)  # не перезаполнять каждый проход
            logger.warning(
                "⚠️ Форма в чате {}: заполнил текст, но нужна загрузка файла (CV) — "
                "загрузи и отправь сам: {}", chat_id, form_url,
            )
            return "form_manual"
        if status == "submit_unconfirmed":
            # заполнили (и файл загрузили), но форма не отправилась — вероятно есть
            # незаполненные обязательные поля (нет данных в профиле). Доделать вручную.
            self._store.mark_message(key)
            logger.warning(
                "⚠️ Форма в чате {}: заполнил, но не отправилась (возможно пустые "
                "обязательные поля) — проверь и отправь сам: {}", chat_id, form_url,
            )
            return "form_manual"
        if status == "login_required":
            logger.warning(
                "⚠️ Форма требует входа в Google — залогиньтесь: `autopilot login-google`. {}",
                form_url,
            )
        else:
            logger.warning("Форма {} в чате {}: {}", form_url, chat_id, status)
        return _RETRY  # временный сбой — переоткроем в следующий проход

    # Факты Максима для анкет (одной строкой в промпт).
    _FORM_FACTS = (
        "имя — Максим Грязнов (англ. Maksim Gryaznov); телефон/WhatsApp — 89178992303; "
        "почта — dev.maksim.gryaznov@gmail.com; Telegram — @dftpnd; направление — Full-stack; "
        "стек — TypeScript, React, микрофронтенды, SSR, Node.js, Python; опыт — 15 лет; "
        "локация — Иннополис; зарплата — от 200 000 ₽; готов к любым формам оформления; "
        "семейное положение — женат."
    )

    def _form_answer(self, question: str, options: list[str], kind: str) -> str:
        """Значение ОДНОГО поля анкеты от лица Максима (LLM+факты). kind: 'text'|'choice'."""
        if kind == "choice" and options:
            return self._brain.complete(
                system=self._prompts.chat_system,
                user=(
                    f"Поле-выбор в анкете: «{question}».\n"
                    f"Варианты: {' | '.join(options)}\n"
                    f"Данные Максима: {self._FORM_FACTS}\n"
                    "Верни РОВНО текст одного подходящего варианта, без пояснений."
                ),
            )
        reply = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                f"Заполни ОДНО поле анкеты работодателя. Название/вопрос поля: «{question}».\n"
                f"Данные Максима: {self._FORM_FACTS}\n"
                "Верни ТОЛЬКО значение этого поля — коротко, на языке вопроса, БЕЗ повтора "
                "вопроса, без пояснений и без лишних данных. Если поле просит только имя — "
                "верни только имя; только контакт — только нужный контакт. "
                "Поле НЕЛЬЗЯ оставлять пустым (форма не отправится). Если точных данных нет — "
                "дай короткое ПРАВДОПОДОБНОЕ значение по смыслу (импровизируй разумно, в духе "
                "профиля). Если совсем никак — поставь прочерк «—»."
            ),
        )
        # Страховка: поле не должно быть пустым (иначе обязательное поле заблокирует
        # отправку). Пусто/токен-пропуск → прочерк.
        val = (reply or "").strip()
        if not val or _FORM_SKIP in val.upper():
            return "—"
        return val

    async def _answer_once(
        self, chat_id: str, messages: list[ChatMessage], last: ChatMessage
    ) -> bool:
        """Ответить на ТЕКУЩЕЕ последнее сообщение бота: кнопкой (если есть) или текстом.

        True — если реально ответили (нажали/отправили). Сообщение НЕ помечает —
        это делает вызывающий цикл при успехе.
        """
        # Если поле ввода доступно — отвечаем ТЕКСТОМ. Кнопки в чате hh — это, как
        # правило, быстрые ВОПРОСЫ кандидата (FAQ: «Где место работы?»/«Какая схема
        # оплаты?»), а НЕ ответы на вопрос бота; жать их нельзя (это «задавало бы
        # вопросы» и не отвечает по сути).
        if await self._adapter.can_send_text():
            reply = self._brain.complete(
                system=self._prompts.chat_system,
                user=(
                    "Переписка с работодателем (снизу — новее):\n"
                    + self._transcript(messages)
                    + "\n\nОтветь на ПОСЛЕДНЕЕ сообщение работодателя, ТОЛЬКО если это "
                    "вопрос, требующий ответа. Если вопроса нет (приветствие, "
                    "благодарность, сообщение о завершении опроса / передаче резюме, "
                    "любой текст без вопроса) — ответь РОВНО одним словом: "
                    + _NO_REPLY + ". Ничего не выдумывай и не пиши вежливостей."
                ),
            )
            # LLM решил, что отвечать не на что (нет вопроса) — молчим.
            if _NO_REPLY in reply.upper() or not reply.strip():
                logger.info("Чат {}: вопроса нет — не отвечаю ({})", chat_id, last.text[:50])
                self._store.mark_message(last.id)
                return False
            approved = await self._guard.allow(
                kind="ответ в чат", context=last.text, proposed=reply
            )
            if not approved:
                return False
            await self._adapter.send_chat_reply(reply)
            logger.info("✅ Ответил в чате на: {}", last.text[:60])
            return True

        # Поля ввода нет — только тогда пробуем кнопки-ОТВЕТЫ (не вопросы, без «?»).
        quick = await self._adapter.chat_quick_replies()
        answers = [q for q in quick if q and not q.strip().endswith("?")]
        if answers:
            return await self._reply_with_button(chat_id, messages, last, answers)
        logger.info("Чат {}: нет поля ввода и кнопок-ответов — пропускаю", chat_id)
        self._store.mark_message(last.id)  # не ретраить каждый проход
        return False

    async def _reply_with_button(
        self, chat_id: str, messages: list[ChatMessage], last: ChatMessage,
        quick: list[str],
    ) -> bool:
        """Выбрать один из вариантов-кнопок через LLM и нажать его."""
        choice = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                "Переписка с работодателем (снизу — новее):\n"
                + self._transcript(messages)
                + "\n\nРаботодатель ждёт ответа кнопкой. Варианты: "
                + " | ".join(quick)
                + "\nВыбери ОДИН вариант и ответь РОВНО его текстом, без пояснений."
            ),
        )
        approved = await self._guard.allow(
            kind="кнопка в чат", context=last.text, proposed=choice
        )
        if not approved:
            return False
        try:
            await self._adapter.click_quick_reply(choice)
        except Exception:  # noqa: BLE001 — кнопку не сматчили: не зацикливаемся на ней
            logger.warning(
                "Чат {}: не нажал кнопку '{}' среди {} — пропускаю", chat_id, choice, quick
            )
            self._store.mark_message(last.id)
            return False
        logger.info("✅ Ответил кнопкой в чате: {}", choice)
        return True

    async def _wait_employer_message(
        self, chat_id: str, seen_ids: set[str]
    ) -> list[ChatMessage] | None:
        """Ждём следующий ход работодателя (сообщение с id не из seen_ids).

        Возвращает свежий список сообщений, если бот прислал новое; None — если за
        таймаут ничего не пришло (вопросы кончились, можно идти дальше).
        """
        waited = 0
        while waited < _WAIT_REPLY_TIMEOUT_S:
            await asyncio.sleep(_WAIT_REPLY_POLL_S)
            waited += _WAIT_REPLY_POLL_S
            try:
                msgs = await self._adapter.read_chat(chat_id)
            except Exception:  # noqa: BLE001
                continue
            if any(m.author != "me" and m.id not in seen_ids for m in msgs):
                logger.info("Бот прислал следующий вопрос — отвечаю дальше")
                return msgs
        return None

    def _is_rejection(self, text: str) -> bool:
        """Отказ ли последнее сообщение работодателя.

        Двухступенчато: сначала дешёвый keyword-гейт (без совпадений — не отказ),
        затем подтверждение LLM (снижает ложные срабатывания на «к сожалению…»).
        """
        low = text.lower()
        if not any(marker in low for marker in _REJECT_MARKERS):
            return False
        try:
            verdict = self._brain.complete_json(
                system=(
                    "Ты классифицируешь сообщение работодателя в чате по отклику на "
                    "вакансию. Отвечай строго JSON без пояснений."
                ),
                user=(
                    f"Сообщение работодателя: «{text}»\n\n"
                    "Это ОКОНЧАТЕЛЬНЫЙ отказ соискателю (кандидатуру отклонили, не "
                    "готовы предложить работу, выбрали другого, вакансия закрыта)? "
                    'Ответь: {"rejection": true} или {"rejection": false}.'
                ),
            )
        except Exception:  # noqa: BLE001 — при сбое LLM не выходим из чата
            logger.exception("LLM-классификация отказа не удалась — считаю не отказом")
            return False
        return bool(verdict.get("rejection"))

    @staticmethod
    def _transcript(messages: list[ChatMessage], limit: int = 10) -> str:
        rows = []
        for m in messages[-limit:]:
            who = "Я" if m.author == "me" else "Работодатель"
            rows.append(f"{who}: {m.text}")
        return "\n".join(rows)
