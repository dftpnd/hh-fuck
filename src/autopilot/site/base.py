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


class DailyLimitReached(Exception):
    """hh исчерпал суточный лимит откликов (200/24ч) — форма недоступна. Прекратить
    проход, вакансию оставить в очереди (не failed): станет доступна после сброса лимита."""


class LikelyRejection(Exception):
    """hh сам прогнозирует отказ на странице отклика («Скорее всего, будет отказ») —
    не отправляем отклик, вакансию помечаем skipped (терминально, в лимит не идёт)."""


class NoCoverLetterField(Exception):
    """Поле сопроводительного не нашлось на форме (сменилась вёрстка/селектор).
    Отклик БЕЗ письма не отправляем; вакансию не записываем — остаётся в пуле."""


class SubmitNotFound(Exception):
    """Кнопка отправки отклика не появилась (сменилась вёрстка/селектор, страница
    не догрузилась). Письмо уже заполнено, но отправить нечем. НЕ вина вакансии:
    не помечаем failed — остаётся в пуле; серия таких подряд прекращает проход
    (см. _FAIL_STREAK_LIMIT в tasks.listings)."""


class CaptchaUnsolved(Exception):
    """hh увёл на капчу и её не решили за отведённое время. Глобальный стоп, а не
    проблема вакансии: сессия зафлагана, следующие отклики упрутся в ту же капчу.
    Вакансию не трогаем — остаётся в пуле до следующего прохода."""


class ResponseUnavailable(Exception):
    """hh увёл форму отклика на forceQuickResponse — вакансия недоступна для отклика
    (снята/ограничена работодателем), хотя сессия авторизована. Не проблема прохода:
    помечаем вакансию unavailable (недоступна всем) и продолжаем со следующей."""


@dataclass(slots=True)
class ChatMessage:
    id: str
    author: str  # "me" — наше сообщение, иначе "employer"
    text: str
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
    # Дата публикации (ISO YYYY-MM-DD) — заполняется при обогащении (enrich), когда
    # вакансию открывают целиком. На выдаче недоступна, поэтому по умолчанию пусто.
    published_at: str = ""
    # Имя компании с карточки выдачи — для правила «одной компании — один отклик в день».
    employer: str = ""


class SiteAdapter(Protocol):
    # --- чат (диалоги с работодателями) ---
    # Открыть раздел чатов (и показать ВСЕ диалоги, не только непрочитанные:
    # «прочитано» ≠ «отвечено», ориентируемся на автора последнего сообщения).
    async def open_chat(self) -> None: ...
    # Включить/выключить фильтр списка «только непрочитанные».
    async def set_unread_filter(self, on: bool) -> None: ...
    # id диалогов-кандидатов (видимые, свежие сверху).
    async def chat_ids(self) -> list[str]: ...
    # Открыть диалог и вернуть его сообщения (author == "me" — наши).
    async def read_chat(self, chat_id: str) -> list[ChatMessage]: ...
    # Доступно ли в СЕЙЧАС открытом диалоге поле ввода (видимо и не disabled).
    # На закрытых/отказных диалогах hh поле блокирует — тогда False.
    async def can_send_text(self) -> bool: ...
    # Отправить текстовый ответ в СЕЙЧАС открытый диалог.
    async def send_chat_reply(self, text: str) -> None: ...
    # Тексты кнопок быстрых ответов в диалоге (напр. «Да», «Нет») и клик по одной —
    # фолбэк, когда бот-работодатель зациклился на текстовом ответе и ждёт клика.
    async def chat_reply_options(self) -> list[str]: ...
    async def click_chat_option(self, text: str) -> bool: ...
    # Выйти из СЕЙЧАС открытого диалога (меню «три точки» справа вверху →
    # «Выйти из чата»). Используется, когда работодатель прислал отказ.
    async def leave_chat(self) -> None: ...
    # Карточки диалогов из списка (со статусом/датой). recent_only=True — собрать
    # только свежие (стоп на чатах старше 2 дней), False — весь список (для очистки).
    async def chat_list_entries(self, recent_only: bool = False) -> list[ChatEntry]: ...
    # Инкрементальный обход виртуализованного списка: карточки, СЕЙЧАС в DOM (без
    # прокрутки), и шаг прокрутки вниз (True — сдвинулись, False — низ). Позволяет
    # обрабатывать каждый свежий чат сразу, не собирая весь список заранее.
    async def visible_chat_cells(self) -> list[ChatEntry]: ...
    async def scroll_chat_list(self) -> bool: ...
    # Выйти из диалога по его id (открывает его и повторяет флоу leave_chat).
    async def leave_chat_by_id(self, chat_id: str) -> None: ...
    # Пройти список сверху вниз и выйти из всех отказов + чатов старше max_age_days,
    # кликая по видимым ячейкам (без прыжков наверх). Возвращает {'left','failed'}.
    async def leave_stale_chats(self, max_age_days: int) -> dict: ...
    # Заполнить форму по ссылке: Google-форма — детерминированным парсером, любая
    # другая — LLM-агентом (brain). answer(q, options, kind) даёт значение поля,
    # cv_path грузится в поля файла, submit=False — заполнить, но не отправлять,
    # shot_dir — куда класть скриншот тупика.
    async def fill_form(self, url, answer, submit: bool, cv_path=None, brain=None,
                        shot_dir=None, tag: str = "form") -> dict: ...

    # --- объявления ---
    async def open_listings(self) -> None: ...
    # Поднять резюме в поиске (страница профиля). Не критично: если кнопки нет
    # (у hh таймер 4 часа) — вернуть 0, а не падать.
    async def bump_resumes(self) -> int: ...
    async def read_listings(self) -> list[Listing]: ...
    # Прочитать вакансии ОДНОГО поиска (группы) по его URL, с пагинацией. Дедуп
    # внутри поиска; вызывающий отвечает за дедуп между группами/историей.
    async def read_search(self, url: str) -> list[Listing]: ...
    # Полное описание вакансии (открывается отдельно, напр. в новой вкладке) плюс
    # проверки состояния на самой вакансии: уже откликались (AlreadyApplied),
    # прогноз отказа (LikelyRejection). Это единственное безопасное место для них —
    # см. open_response.
    async def read_listing_details(self, listing: Listing) -> str: ...
    # Открыть форму отклика. У hh сам переход на форму СОЗДАЁТ отклик (пустой,
    # без письма), поэтому звать только с готовым письмом: следом обязан идти
    # submit_response. Отсюда вылетает лишь то, что видно только на форме:
    # капча / вакансия недоступна / суточный лимит.
    async def open_response(self, listing: Listing) -> None: ...
    # Заполнить и отправить отклик на уже открытой open_response форме.
    # answer_question(вопрос, варианты) -> ответ. Для свободного текста варианты =
    # пустой список; для выбора — список вариантов, ответ должен быть одним из них.
    async def submit_response(
        self, listing: Listing, text: str, answer_question: Callable[[str, list[str]], str]
    ) -> None: ...
