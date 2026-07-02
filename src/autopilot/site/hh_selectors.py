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

    # --- страница вакансии /vacancy/<id> ---
    vacancy_description = "[data-qa='vacancy-description']"

    # --- форма отклика (/applicant/vacancy_response?vacancyId=<id>) ---
    response_url = "https://hh.ru/applicant/vacancy_response?vacancyId={vid}"
    letter_toggle = "[data-qa='vacancy-response-letter-toggle']"
    letter_input = "[data-qa='vacancy-response-popup-form-letter-input']"
    letter_submit = "[data-qa='vacancy-response-submit-popup']"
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
    chat_quick_button = "[class*='buttons-wrapper'] button"
    chat_menu_button = "[data-qa='chatik-chat-menu'], [data-qa*='kebab'], [data-qa*='menu-button']"
    chat_leave_item = "[data-qa='chatik-chat-menu-leave'], [data-qa*='leave']"


def vacancy_id(url: str) -> str:
    m = _VACANCY_ID_RE.search(url)
    return m.group(1) if m else url


def age_days(when: str, today: date) -> int:
    """Возраст ячейки по тексту времени из списка: «17:48»→0, «24.06»/«24.06.25»→дни."""
    when = (when or "").strip()
    if not when or ":" in when:  # «HH:MM» = сегодня
        return 0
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
