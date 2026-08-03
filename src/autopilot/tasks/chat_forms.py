"""Обработка присланной работодателем Google-формы (SRP + Information Expert:
единственный владелец логики «заполнить анкету и решить статус»).

Детект ссылки — в chat_rules.find_form_url; DOM-механика — в site/gform (через
adapter.fill_form); здесь — оркестрация: дедуп (одна форма на чат), ответы полей
через LLM+профиль, интерпретация статуса заполнения в наш статус чата.
"""
from __future__ import annotations

import hashlib
from urllib.parse import urlparse

from loguru import logger

from ..config import Prompts
from ..llm import QwenBrain
from ..site.base import SiteAdapter
from ..store import Store

# Токен LLM «нет данных для поля» → поле оставить пустым (страховка → прочерк).
_FORM_SKIP = "ПРОПУСТИТЬ"
# У reasoning-моделей (deepseek-v4-flash) рассуждение перед коротким ответом на
# поле анкеты само по себе съедает сотни токенов — см. STEP_MAX_TOKENS в webform/agent.py.
FIELD_MAX_TOKENS = 4096
# Профиль по умолчанию БЕЗ личных контактов. Полные факты (имя/телефон/почта/…) —
# в конфиге (SiteBundle.form_facts), чтобы личные данные не попадали в репозиторий.
_DEFAULT_FACTS = (
    "направление — Full-stack; стек — TypeScript, React, Node.js, Python; "
    "опыт — 15 лет; формат — удалённо; готов к любым формам оформления."
)


class FieldAnswerer:
    """Значение ОДНОГО поля анкеты от лица кандидата (LLM+факты). kind: 'text'|'choice'.

    Общая логика между боевым чат-пайплайном (FormHandler) и отладочной командой
    `autopilot fill-form` — обе должны отвечать на поля формы одинаково, иначе
    живая проверка перед включением боевого пути ничего не гарантирует."""

    def __init__(self, brain: QwenBrain, prompts: Prompts, facts: str = "") -> None:
        self._brain = brain
        self._prompts = prompts
        self._facts = facts or _DEFAULT_FACTS  # личные факты — из конфига form_facts

    def __call__(self, question: str, options: list[str], kind: str) -> str:
        if kind == "choice" and options:
            return self._brain.complete(
                system=self._prompts.chat_system,
                user=(
                    f"Поле-выбор в анкете: «{question}».\n"
                    f"Варианты: {' | '.join(options)}\n"
                    f"Данные кандидата: {self._facts}\n"
                    "Верни РОВНО текст одного подходящего варианта, без пояснений."
                ),
                max_tokens=FIELD_MAX_TOKENS,
            )
        reply = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                f"Заполни ОДНО поле анкеты работодателя. Название/вопрос поля: «{question}».\n"
                f"Данные кандидата: {self._facts}\n"
                "Верни ТОЛЬКО значение этого поля — коротко, на языке вопроса, БЕЗ повтора "
                "вопроса, без пояснений и без лишних данных. Если поле просит только имя — "
                "верни только имя; только контакт — только нужный контакт. "
                "Поле НЕЛЬЗЯ оставлять пустым (форма не отправится). Если точных данных нет — "
                "дай короткое ПРАВДОПОДОБНОЕ значение по смыслу (импровизируй разумно, в духе "
                "профиля). Если совсем никак — поставь прочерк «—»."
            ),
            max_tokens=FIELD_MAX_TOKENS,
        )
        val = (reply or "").strip()
        if not val or _FORM_SKIP in val.upper():
            return "—"  # обязательное поле не должно быть пустым
        return val


def normalize_form_url(url: str) -> str:
    """Канонический вид ссылки для дедупа: без схемы-регистра, «www.», якоря и хвостового «/»."""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if parsed.port:
        host = f"{host}:{parsed.port}"
    path = (parsed.path or "").rstrip("/")
    tail = f"?{parsed.query}" if parsed.query else ""
    return f"{host}{path}{tail}" if host else (url or "").strip()


def form_key(chat_id: str, form_url: str) -> str:
    """Ключ дедупа «форма обработана»: чат + САМА ССЫЛКА.

    Ключ только по чату отдавал единственный слот первому же сообщению со словом
    «заполните» и любым URL (хоть ссылкой на блог) — настоящая анкета, присланная
    следом, уже не обрабатывалась никогда."""
    digest = hashlib.sha1(normalize_form_url(form_url).encode("utf-8")).hexdigest()[:10]
    return f"form:{chat_id}:{digest}"


def legacy_form_key(chat_id: str) -> str:
    """Ключ дедупа ДО перехода на «чат + ссылка»: чат целиком.

    В боевой БД такими ключами помечены уже обработанные (и отправленные!) анкеты.
    Читаем их вечно: перестать — значит заново заполнить и отправить работодателю
    вторую анкету. Пишем только новый ключ."""
    return f"form:{chat_id}"


class FormHandler:
    def __init__(
        self, adapter: SiteAdapter, brain: QwenBrain, store: Store, prompts: Prompts,
        form_submit: bool, cv_path=None, facts: str = "", profile: str = "fullstack",
        notifier=None, shot_dir=None,
    ) -> None:
        self._adapter = adapter
        self._brain = brain
        self._store = store
        self._prompts = prompts
        self._form_submit = form_submit
        self._cv_path = cv_path
        self._profile = profile
        self._notify = notifier
        self._shot_dir = shot_dir
        self._answerer = FieldAnswerer(brain, prompts, facts)

    async def handle(self, chat_id: str, form_url: str, entry=None) -> str:
        """Заполнить (и, если разрешено, отправить) форму. Одна ССЫЛКА — один раз.
        Возвращает наш статус чата: form_done | form_manual | retry."""
        key = form_key(chat_id, form_url)
        if self._store.message_seen(key):
            return "form_done"  # эту форму в этом чате уже обрабатывали
        if self._store.message_seen(legacy_form_key(chat_id)):
            # Метка старого формата (чат целиком) — анкета уже уходила работодателю.
            logger.info("📝 Чат {}: форма помечена старым ключом — не трогаю", chat_id)
            return "form_done"
        logger.info("📝 Чат {}: нашёл форму {} — заполняю", chat_id, form_url)
        res = await self._adapter.fill_form(
            form_url, self._answer, self._form_submit, self._cv_path,
            brain=self._brain, shot_dir=self._shot_dir, tag=chat_id,
        ) or {}
        status = res.get("status")
        filled = res.get("filled", 0)
        if status in ("submitted", "filled"):
            self._store.mark_message(key)
            logger.info("📝 Форма в чате {}: {} (полей {})", chat_id, status, filled)
            if status == "submitted":  # реально отправлена — отписываемся в чат и в TG
                self._store.log_event(self._profile, "form_filled")
                await self._notify_filled(chat_id)
                await self._ping_submitted(entry, form_url, filled)
            return "form_done"
        if status in ("stuck", "needs_file", "submit_unconfirmed"):
            self._store.mark_message(key)  # заполнили, но доделать вручную
            reason = res.get("reason") or status
            logger.warning(
                "⚠️ Форма в чате {}: заполнил, но нужно доделать самому ({}): {}",
                chat_id, reason, form_url,
            )
            await self._ping_stuck(entry, form_url, reason, res.get("shot", ""))
            return "form_manual"
        if status == "login_required":
            logger.warning(
                "⚠️ Форма требует входа в Google — залогиньтесь: `autopilot login-google`. {}",
                form_url,
            )
        else:
            logger.warning("Форма {} в чате {}: {}", form_url, chat_id, status)
        return "retry"  # временный сбой — переоткроем в следующий проход

    async def _ping_submitted(self, entry, form_url: str, filled: int) -> None:
        if self._notify is None or entry is None:
            return
        try:
            await self._notify.notify_form_submitted(entry, form_url, filled)
        except Exception:  # noqa: BLE001 — уведомление не критично, статус уже решён
            logger.exception("Не удалось отправить TG-пинг об отправленной форме {}", form_url)

    async def _ping_stuck(self, entry, form_url: str, reason: str, shot: str) -> None:
        if self._notify is None or entry is None:
            return
        try:
            await self._notify.notify_form_stuck(entry, form_url, reason, shot)
        except Exception:  # noqa: BLE001 — уведомление не критично, статус уже решён
            logger.exception("Не удалось отправить TG-пинг о застрявшей форме {}", form_url)

    async def _notify_filled(self, chat_id: str) -> None:
        """После реальной отправки формы — короткое сообщение работодателю в чат.
        Чат уже открыт (его читали перед обработкой формы); форма заполнялась в отдельной
        вкладке, поэтому окно чата на месте. Сбой уведомления не должен ломать статус."""
        msg = "Здравствуйте! Заполнил форму, спасибо."
        try:
            if await self._adapter.can_send_text():
                await self._adapter.send_chat_reply(msg)
                logger.info("📝 Чат {}: отписал в чат, что форма заполнена", chat_id)
            else:
                logger.info("Чат {}: нет поля ввода — не смог отписать про форму", chat_id)
        except Exception:  # noqa: BLE001 — уведомление не критично
            logger.exception("Не удалось отписать в чат {} про заполненную форму", chat_id)

    def _answer(self, question: str, options: list[str], kind: str) -> str:
        return self._answerer(question, options, kind)
