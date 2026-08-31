"""Селекторы hh.ru (data-qa) и чистые хелперы. Меняются редко — проверяйте при поломке.

Вынесено из hh.py (SRP: конфигурация селекторов + разбор строк отдельно от поведения).
"""
from __future__ import annotations

import re
from datetime import date

# Реальный id вакансии из ссылки вида https://hh.ru/vacancy/12345678?...
_VACANCY_ID_RE = re.compile(r"/vacancy/(\d+)")


class Sel:
    """Селекторы hh.ru (data-qa)."""

    # --- страница поиска /search/vacancy ---
    card = "[data-qa='vacancy-serp__vacancy'], [data-qa='vacancy-serp__vacancy_premium']"
    card_title = "[data-qa='serp-item__title']"
    card_employer = "[data-qa='vacancy-serp__vacancy-employer-text']"

    # --- профиль соискателя: поднять резюме в поиске ---
    # hh даёт кнопку раз в 4 часа; когда таймер не вышел — её на странице нет.
    profile_url = "https://hh.ru/applicant/profile/me?hhtmFrom=main&hhtmFromLabel=header"
    resume_update_button = (
        "[data-qa~='resume-update-button']:not([disabled]), "
        "[data-qa='resume-update-button resume-update-button_actions']"
    )

    # --- страница вакансии /vacancy/<id> ---
    vacancy_description = "[data-qa='vacancy-description']"
    # Состояние отклика ВИДНО на самой вакансии — и это единственное безопасное место
    # для проверки: переход на response_url у hh СРАЗУ создаёт пустой отклик.
    # «Откликнуться» — отклика ещё нет; «Чат»/«Откликнуться повторно»/«Приложить
    # сопроводительное» — отклик уже есть.
    vacancy_apply_button = "[data-qa='vacancy-response-link-top']"
    vacancy_responded = (
        "[data-qa='vacancy-response-link-view-topic'], "
        "[data-qa='vacancy-response-link-top-again'], "
        "[data-qa='responded-success-attach-cover-letter']"
    )
    # Дата публикации: у hh на этом блоке НЕТ стабильного data-qa (проверено на живой
    # странице — просто <div>Вакансия опубликована <span>6 июля 2026</span> в Москве</div>).
    # Поэтому находим блок по тексту-якорю и парсим дату из него (parse_publication_date).
    publication_anchor = "Вакансия опубликована"

    # --- форма отклика (/applicant/vacancy_response?vacancyId=<id>) ---
    response_url = "https://hh.ru/applicant/vacancy_response?vacancyId={vid}"
    # Тоггл и поле письма: у hh несколько вариантов вёрстки формы (попап/страница,
    # A/B с ~июля 2026), поэтому селекторы — через запятую, первый видимый выигрывает.
    letter_toggle = (
        "[data-qa='vacancy-response-letter-toggle'], "
        "[data-qa='vacancy-response-letter-toggle-text'], "
        "button:has-text('сопроводительное'):not(:has-text('без'))"
    )
    letter_input = (
        "[data-qa='vacancy-response-popup-form-letter-input'], "
        "[data-qa='vacancy-response-letter-input'], "
        "textarea[data-qa*='letter'], "
        "textarea[name='letter']"
    )
    # Две вёрстки кнопки отправки: обычная форма отклика и форма «дописать письмо к
    # уже созданному отклику» (vacancy-response-letter-submit).
    letter_submit = (
        "[data-qa='vacancy-response-submit-popup'], "
        "[data-qa='vacancy-response-letter-submit']"
    )
    relocation_confirm = "[data-qa='relocation-warning-confirm']"

    # Вопросы работодателя: блок, текст вопроса, варианты (радио) — label[data-qa='cell'].
    task_block = "[data-qa='task-body']"
    task_question = "[data-qa='task-question']"
    task_option = "label[data-qa='cell']"

    # --- чат (https://hh.ru/chat) ---
    chat_unread_filter = "[data-qa='chatik-checkbox-only-unread']"
    chat_cell = "[data-qa^='chatik-open-chat-']"
    chat_input = "textarea[data-qa='chatik-new-message-text']"
    chat_send = "[data-qa='chatik-do-send-message']"
    chat_menu_button = "[data-qa='chatik-chat-menu'], [data-qa*='kebab'], [data-qa*='menu-button']"
    chat_leave_item = "[data-qa='chatik-chat-menu-leave'], [data-qa*='leave']"


def vacancy_id(url: str) -> str:
    m = _VACANCY_ID_RE.search(url)
    return m.group(1) if m else url


# Дни недели в ячейке списка чатов (нумерация как в date.weekday(): понедельник = 0).
_RU_WEEKDAYS = {"пн": 0, "вт": 1, "ср": 2, "чт": 3, "пт": 4, "сб": 5, "вс": 6}


def age_days(when: str, today: date) -> int:
    """Возраст ячейки по тексту времени из списка: «17:48»→0, «вчера»→1,
    день недели («вт») → 2–7 дней назад, «24.06»/«24.06.25»→дни."""
    when = (when or "").strip()
    if not when or ":" in when:  # «HH:MM» = сегодня
        return 0
    low = when.lower()
    if low == "вчера":
        return 1
    weekday = _RU_WEEKDAYS.get(low)
    if weekday is not None:
        # hh пишет день недели для последней недели; сегодняшний день недели в ячейке
        # означает ровно неделю назад (сегодня было бы «HH:MM»).
        return (today.weekday() - weekday) % 7 or 7
    parts = when.split(".")
    try:
        d, m = int(parts[0]), int(parts[1])
        if len(parts) >= 3:
            y = int(parts[2])
            y += 2000 if y < 100 else 0
        else:
            y = today.year
        dt = date(y, m, d)
        if dt > today:  # год не указан, а дата «в будущем» → прошлый год
            dt = date(y - 1, m, d)
        return (today - dt).days
    except (ValueError, IndexError):
        return 0


_RU_MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
# «… 5 июля 2026 …» (день, месяц-словом, год) в любом месте строки.
_PUB_DATE_RE = re.compile(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})", re.IGNORECASE)


def parse_publication_date(text: str) -> str:
    """ISO-дата (YYYY-MM-DD) из фразы hh «Вакансия опубликована 5 июля 2026 …».

    Пусто, если день/месяц/год не распознаны (селектор мог отдать не тот блок)."""
    m = _PUB_DATE_RE.search(text or "")
    if not m:
        return ""
    day, month_word, year = m.group(1), m.group(2).lower(), m.group(3)
    month = _RU_MONTHS.get(month_word)
    if month is None:
        return ""
    try:
        return date(int(year), month, int(day)).isoformat()
    except ValueError:
        return ""


def match_option(chosen: str, options: list[str]) -> int:
    """Индекс варианта, к которому относится ответ LLM. -1 если не сопоставили."""
    norm = lambda s: " ".join(s.lower().split())  # noqa: E731
    c = norm(chosen)
    for i, o in enumerate(options):
        if norm(o) == c:
            return i
    for i, o in enumerate(options):  # мягкое совпадение (вхождение)
        o_n = norm(o)
        if c and (c in o_n or o_n in c):
            return i
    return -1
