"""Чистые правила-предикаты для чата (без I/O и состояния) — легко тестировать.

GRASP Information Expert: каждое правило знает только про свои данные (текст/имя/
статус ячейки/сообщения) и возвращает решение. Никаких обращений к сети/БД/LLM.
"""
from __future__ import annotations

import re

from ..site.base import ChatMessage

# Имена, означающие бота-помощника (а не живого рекрутёра) — таким отвечаем.
_BOT_NAME_MARKERS = ("ии-помощник", "ии помощник", "помощник", "ассистент", "бот")

# Ссылка на Google-форму в сообщении работодателя (иногда просят заполнить анкету).
_FORM_URL_RE = re.compile(r"https?://(?:forms\.gle/\S+|docs\.google\.com/forms/\S+)")

# Фразы бота, означающие, что вопросы закончились (отвечать больше не надо).
_FINAL_MARKERS = (
    "ответы приняты", "ответ принят", "ваши ответы",
    "передал работодателю", "передан работодателю", "переданы работодателю",
    "спасибо за ответы", "спасибо за ваши ответы",
    "благодарим за ответы", "благодарю за ответы",
    "ответы отправлены", "отправлены работодателю", "отправил работодателю",
    "ожидайте ответа", "ожидайте решения", "рассмотрим", "с вами свяжутся",
    # финалы ИИ-помощника hh (варианты формулировок):
    "представитель работодателя", "представителю работодателя",
    "ознакомится с вашим резюме", "передам её представителю", "передам представителю",
    "продолжит обсуждение", "обсуждение с вами лично",
    "продолжит с вами общение", "продолжит общение", "спасибо за информацию",
    "моя часть работы завершена", "резюме передано", "продолжит с вами общение напрямую",
)

# Маркеры отказа: НЕОБХОДИМОЕ условие (дешёвый гейт перед LLM). Точность важнее полноты —
# выход из чата необратим, лучше пропустить нестандартную формулировку.
_REJECT_MARKERS = (
    "отказ", "к сожалению", "отклон", "не готовы предложить", "не подош",
    "не подходит", "не подходите", "выбрали другого", "выбор пал",
    "вакансия закрыта", "позиция закрыта", "не будем продолжать",
    "приняли решение отказ",
)


# Окно свежести чата: отвечаем на всё, что требует ответа не старее этого срока.
FRESH_DAYS = 5


def is_fresh(age_days: int) -> bool:
    """Диалог в окне свежести (возраст ячейки ≤ FRESH_DAYS дней).

    Возраст считает age_days() по тексту времени ячейки: «HH:MM»→0, «вчера»→1,
    день недели → 2–7, «24.06» → точные дни."""
    return age_days <= FRESH_DAYS


def is_interview(status: str) -> bool:
    """Статус ячейки = метка «Собеседование» (ТОЧНОЕ совпадение, не «содержит»)."""
    return (status or "").strip().lower() == "собеседование"


def is_human_sender(name: str) -> bool:
    """Сообщение от живого рекрутёра (человеческое имя-автор), а не от бота-помощника.
    Пустое имя или «ИИ-помощник»/«ассистент»/«бот» — это бот (отвечаем)."""
    n = (name or "").strip().lower()
    if not n:
        return False
    return not any(mk in n for mk in _BOT_NAME_MARKERS)


def looks_final(text: str) -> bool:
    """Сообщение бота означает завершение опроса (вопросов больше нет)."""
    low = (text or "").lower()
    return any(mk in low for mk in _FINAL_MARKERS)


def reject_keyword_hit(text: str) -> bool:
    """Дешёвый keyword-гейт отказа (без совпадений — точно не отказ, LLM не зовём)."""
    low = (text or "").lower()
    return any(mk in low for mk in _REJECT_MARKERS)


# Метки ячейки-статуса, означающие отказ (в т.ч. англоязычный UI hh).
_REJECT_STATUS_MARKERS = ("отказ", "rejection", "rejected", "declined")


def status_is_rejection(status: str) -> bool:
    """Статус ячейки списка помечен отказом («Отказ»/«Rejection»/«Declined») — надёжнее
    разбора текста: ловит и англоязычные отказы, которые keyword-гейт по тексту пропустит."""
    s = (status or "").strip().lower()
    return any(mk in s for mk in _REJECT_STATUS_MARKERS)


# --- Кому отдать ход: контакты (сразу пользователю) и шум (молчим) ---

# Телефон РФ: ведущий +7/8/7 и 10 национальных цифр, между цифрами допустимы
# пробелы/скобки/дефисы. Так не ловим голые длинные числа (id вакансий, артикулы).
_PHONE_RE = re.compile(r"(?:\+7|8|7)[\s\-()]*(?:\d[\s\-()]*){10}")
# Телеграм-ник @name (5+ символов) — но не e-mail (перед @ не должно быть слова).
_TG_RE = re.compile(r"(?<![\w.])@[A-Za-z][A-Za-z0-9_]{4,}")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# Ссылки на мессенджеры/созвоны.
_CONTACT_URL_RE = re.compile(
    r"https?://(?:t\.me/|wa\.me/|api\.whatsapp\.com/|meet\.google\.com/|"
    r"zoom\.us/|telemost\.yandex\.)", re.IGNORECASE
)

# Сводка ИИ-помощника hh: пересказ уже заданных нам вопросов и наших ответов.
# Ответа не ждёт — ни отвечать, ни пинговать не нужно.
_ASSISTANT_DIGEST_MARKERS = (
    "ии-помощник получил согласие", "ии помощник получил согласие",
    "в разговоре с кандидатом я узнал",
)

# Приглашение бота-помощника hh на ЧУЖУЮ вакансию: отвечать нечем (только кнопка).
_INVITATION_MARKERS = ("ответьте на приглашение",)


def looks_like_assistant_digest(text: str) -> bool:
    """Сводка ИИ-помощника hh о нашем же опросе (не вопрос к нам)."""
    low = (text or "").lower()
    return any(mk in low for mk in _ASSISTANT_DIGEST_MARKERS)


def looks_like_vacancy_invitation(text: str) -> bool:
    """Приглашение бота-помощника hh откликнуться на вакансию (ответ — только кнопкой)."""
    low = (text or "").lower()
    return any(mk in low for mk in _INVITATION_MARKERS)


def has_contacts(text: str) -> bool:
    """В сообщении работодателя оставлены контакты для связи (телефон/тг/почта/ссылка)."""
    t = text or ""
    return bool(
        _EMAIL_RE.search(t)
        or _TG_RE.search(t)
        or _CONTACT_URL_RE.search(t)
        or _PHONE_RE.search(t)
    )


def find_form_url(messages: list[ChatMessage]) -> str | None:
    """Последняя ссылка на Google-форму в сообщениях работодателя (не наших)."""
    found = None
    for m in messages:
        if m.author == "me":
            continue
        mm = _FORM_URL_RE.search(m.text or "")
        if mm:
            found = mm.group(0).rstrip(").,;")
    return found


# Ссылка на анкету/форму НЕ-Google (её мы не заполняем — выносим в TG, заполнит человек).
_KNOWN_FORM_HOST_RE = re.compile(
    r"https?://\S*?(?:forms\.gle|docs\.google\.com/forms|forms\.yandex|"
    r"forms\.office\.com|forms\.microsoft\.com|typeform\.com|surveymonkey\.|"
    r"jotform\.|survio\.|anketolog\.ru|simpoll\.ru|testograf\.ru|webanketa\.com|"
    r"survey)\S*",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://\S+")
_FORM_INTENT_MARKERS = ("анкет", "заполнит", "заполни ", "опросник", "google-форм", "гугл-форм")
_URL_TRAIL = ").,;»\"'"


def find_form_link(text: str) -> str | None:
    """Ссылка на форму/анкету в тексте одного сообщения — для TG-пинга «заполнить вручную».
    Сначала известные хосты форм; иначе любой URL при явном намёке на анкету в тексте."""
    t = text or ""
    known = _KNOWN_FORM_HOST_RE.search(t)
    if known:
        return known.group(0).rstrip(_URL_TRAIL)
    if any(mk in t.lower() for mk in _FORM_INTENT_MARKERS):
        url = _URL_RE.search(t)
        if url:
            return url.group(0).rstrip(_URL_TRAIL)
    return None


def find_form_link_in(messages) -> str | None:
    """Ссылка на анкету в треде: идём с конца, свои сообщения пропускаем.
    Шире, чем find_form_url: ловит не только Google-формы."""
    for m in reversed(list(messages or [])):
        if getattr(m, "author", "") == "me":
            continue
        link = find_form_link(getattr(m, "text", "") or "")
        if link:
            return link
    return None
