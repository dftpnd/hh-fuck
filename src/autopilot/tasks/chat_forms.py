"""Обработка присланной работодателем Google-формы (SRP + Information Expert:
единственный владелец логики «заполнить анкету и решить статус»).

Детект ссылки — в chat_rules.find_form_url; DOM-механика — в site/gform (через
adapter.fill_form); здесь — оркестрация: дедуп (одна форма на чат), ответы полей
через LLM+профиль, интерпретация статуса заполнения в наш статус чата.
"""
from __future__ import annotations

from loguru import logger

from ..config import Prompts
from ..llm import QwenBrain
from ..site.base import SiteAdapter
from ..store import Store

# Токен LLM «нет данных для поля» → поле оставить пустым (страховка → прочерк).
_FORM_SKIP = "ПРОПУСТИТЬ"
# Факты Максима для анкет (одной строкой в промпт).
_FORM_FACTS = (
    "имя — Максим Грязнов (англ. Maksim Gryaznov); телефон/WhatsApp — 89178992303; "
    "почта — dev.maksim.gryaznov@gmail.com; Telegram — @dftpnd; направление — Full-stack; "
    "стек — TypeScript, React, микрофронтенды, SSR, Node.js, Python; опыт — 15 лет; "
    "локация — Иннополис; зарплата — от 200 000 ₽; готов к любым формам оформления; "
    "семейное положение — женат."
)


class FormHandler:
    def __init__(
        self, adapter: SiteAdapter, brain: QwenBrain, store: Store, prompts: Prompts,
        form_submit: bool, cv_path=None,
    ) -> None:
        self._adapter = adapter
        self._brain = brain
        self._store = store
        self._prompts = prompts
        self._form_submit = form_submit
        self._cv_path = cv_path

    async def handle(self, chat_id: str, form_url: str) -> str:
        """Заполнить (и, если разрешено, отправить) форму. Один раз на чат. Возвращает
        наш статус чата: form_done | form_manual | retry."""
        key = f"form:{chat_id}"
        if self._store.message_seen(key):
            return "form_done"  # эту форму в этом чате уже обрабатывали
        logger.info("📝 Чат {}: нашёл форму {} — заполняю", chat_id, form_url)
        res = await self._adapter.fill_form(
            form_url, self._answer, self._form_submit, self._cv_path
        )
        status = (res or {}).get("status")
        if status in ("submitted", "filled"):
            self._store.mark_message(key)
            logger.info(
                "📝 Форма в чате {}: {} (полей {})", chat_id, status, (res or {}).get("filled", 0)
            )
            return "form_done"
        if status in ("needs_file", "submit_unconfirmed"):
            self._store.mark_message(key)  # заполнили, но доделать вручную
            logger.warning(
                "⚠️ Форма в чате {}: заполнил ({}), но нужно доделать/отправить самому: {}",
                chat_id, status, form_url,
            )
            return "form_manual"
        if status == "login_required":
            logger.warning(
                "⚠️ Форма требует входа в Google — залогиньтесь: `autopilot login-google`. {}",
                form_url,
            )
        else:
            logger.warning("Форма {} в чате {}: {}", form_url, chat_id, status)
        return "retry"  # временный сбой — переоткроем в следующий проход

    def _answer(self, question: str, options: list[str], kind: str) -> str:
        """Значение ОДНОГО поля анкеты от лица Максима (LLM+факты). kind: 'text'|'choice'."""
        if kind == "choice" and options:
            return self._brain.complete(
                system=self._prompts.chat_system,
                user=(
                    f"Поле-выбор в анкете: «{question}».\n"
                    f"Варианты: {' | '.join(options)}\n"
                    f"Данные Максима: {_FORM_FACTS}\n"
                    "Верни РОВНО текст одного подходящего варианта, без пояснений."
                ),
            )
        reply = self._brain.complete(
            system=self._prompts.chat_system,
            user=(
                f"Заполни ОДНО поле анкеты работодателя. Название/вопрос поля: «{question}».\n"
                f"Данные Максима: {_FORM_FACTS}\n"
                "Верни ТОЛЬКО значение этого поля — коротко, на языке вопроса, БЕЗ повтора "
                "вопроса, без пояснений и без лишних данных. Если поле просит только имя — "
                "верни только имя; только контакт — только нужный контакт. "
                "Поле НЕЛЬЗЯ оставлять пустым (форма не отправится). Если точных данных нет — "
                "дай короткое ПРАВДОПОДОБНОЕ значение по смыслу (импровизируй разумно, в духе "
                "профиля). Если совсем никак — поставь прочерк «—»."
            ),
        )
        val = (reply or "").strip()
        if not val or _FORM_SKIP in val.upper():
            return "—"  # обязательное поле не должно быть пустым
        return val
