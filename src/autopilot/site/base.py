"""Контракт адаптера сайта.

Логика (chat/listings) работает только с этими структурами и методами,
не зная деталей конкретного сайта. Чтобы поддержать новый сайт —
реализуйте новый адаптер под этот же интерфейс.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol


class ResponseNeedsQuestions(Exception):
    """Отклик требует ответов на вопросы работодателя — авто-отправка невозможна."""


class AlreadyApplied(Exception):
    """На вакансию уже откликались (hh не показывает форму) — записать applied, пропустить."""


@dataclass(slots=True)
class ChatMessage:
    id: str
    author: str
    text: str
    today: bool = True  # получено сегодня (по разделителю дат в переписке)
    recent: bool = True  # получено за последние 2 дня (сегодня/вчера)
    author_name: str = ""  # имя автора-рекрутёра (у сообщений бота пусто/«ИИ-помощник»)


@dataclass(slots=True)
class ChatEntry:
    """Карточка диалога в списке (для массовой очистки без открытия чата)."""

    id: str
    title: str  # вакансия
    employer: str
    status: str  # текст статуса/превью последнего сообщения («Отказ»/«Отклик…»)
    when_text: str  # время из ячейки: «17:48» (сегодня) или «24.06» (дата)
    rejected: bool  # статус — отказ (красный «Отказ»)
    age_days: int  # возраст по дате последней активности; 0 = сегодня


@dataclass(slots=True)
class Listing:
    id: str
    title: str
    body: str
    url: str


class SiteAdapter(Protocol):
    # --- чат (диалоги с работодателями) ---
    # Открыть раздел чатов (и показать ВСЕ диалоги, не только непрочитанные:
    # «прочитано» ≠ «отвечено», ориентируемся на автора последнего сообщения).
    async def open_chat(self) -> None: ...
    # id диалогов-кандидатов (видимые, свежие сверху).
    async def chat_ids(self) -> list[str]: ...
    # Открыть диалог и вернуть его сообщения (author == "me" — наши).
    async def read_chat(self, chat_id: str) -> list[ChatMessage]: ...
    # Кнопки быстрого ответа (Да/Нет/…) в открытом диалоге, если есть.
    async def chat_quick_replies(self) -> list[str]: ...
    # Кликнуть кнопку быстрого ответа с данным текстом.
    async def click_quick_reply(self, label: str) -> None: ...
    # Доступно ли в СЕЙЧАС открытом диалоге поле ввода (видимо и не disabled).
    # На закрытых/отказных диалогах hh поле блокирует — тогда False.
    async def can_send_text(self) -> bool: ...
    # Отправить текстовый ответ в СЕЙЧАС открытый диалог.
    async def send_chat_reply(self, text: str) -> None: ...
    # Выйти из СЕЙЧАС открытого диалога (меню «три точки» справа вверху →
    # «Выйти из чата»). Используется, когда работодатель прислал отказ.
    async def leave_chat(self) -> None: ...
    # Карточки диалогов из списка (со статусом/датой). recent_only=True — собрать
    # только свежие (стоп на чатах старше 2 дней), False — весь список (для очистки).
    async def chat_list_entries(self, recent_only: bool = False) -> list[ChatEntry]: ...
    # Выйти из диалога по его id (открывает его и повторяет флоу leave_chat).
    async def leave_chat_by_id(self, chat_id: str) -> None: ...
    # Пройти список сверху вниз и выйти из всех отказов + чатов старше max_age_days,
    # кликая по видимым ячейкам (без прыжков наверх). Возвращает {'left','failed'}.
    async def leave_stale_chats(self, max_age_days: int) -> dict: ...
    # Открыть Google-форму по ссылке и заполнить её через answer(q, options, kind),
    # (если задан) загрузить cv_path в поле файла, затем (если submit) отправить.
    async def fill_form(self, url, answer, submit: bool, cv_path=None) -> dict: ...

    # --- объявления ---
    async def open_listings(self) -> None: ...
    async def read_listings(self) -> list[Listing]: ...
    # Полное описание вакансии (открывается отдельно, напр. в новой вкладке).
    async def read_listing_details(self, listing: Listing) -> str: ...
    # answer_question(вопрос, варианты) -> ответ. Для свободного текста варианты =
    # пустой список; для выбора — список вариантов, ответ должен быть одним из них.
    async def respond_to_listing(
        self, listing: Listing, text: str, answer_question: Callable[[str, list[str]], str]
    ) -> None: ...
