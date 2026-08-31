"""Разбор и выполнение ОДНОГО действия агента над страницей.

Агент решает только «куда» (ref) и «что сделать»; текст поля даёт колбэк answer —
тот же, что заполняет Google-формы. Здесь только валидация и DOM-механика.
"""
from __future__ import annotations

import json
import re

from loguru import logger

ALLOWED = ("fill", "choose", "check", "upload", "click", "done")
_JSON_RE = re.compile(r"\{.*?\}", re.DOTALL)


def parse_action(raw: str) -> dict | None:
    """JSON-действие из ответа LLM. None — мусор или действие вне ALLOWED."""
    m = _JSON_RE.search(raw or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    action = str(data.get("action") or "").strip().lower()
    if action not in ALLOWED:
        return None
    try:
        ref = int(data.get("ref", -1))
    except (ValueError, TypeError):
        ref = -1
    return {"action": action, "ref": ref}


def _by_ref(elements: list[dict], ref: int) -> dict | None:
    for el in elements:
        if el.get("ref") == ref:
            return el
    return None


def validate(action: dict, elements: list[dict], cv_path=None) -> str:
    """Пустая строка — действие исполнимо; иначе причина отказа (в лог и в промпт).

    Уход на чужой хост ловится флагом `foreign` из снимка: он посчитан в самой
    странице против ЖИВОГО location, поэтому редирект на сторонний ATS не делает
    всю форму «чужой» (в отличие от сверки с origin стартового URL)."""
    action_type = action["action"]
    if action_type == "done":
        return ""
    el = _by_ref(elements, action["ref"])
    if el is None:
        return f"элемента ref={action['ref']} нет на странице"
    el_kind = el.get("kind", "")
    if action_type == "fill" and el_kind != "text":
        return f"fill требует text, а элемент имеет kind={el_kind}"
    if action_type == "choose" and el_kind not in ("choice", "select"):
        return f"choose требует choice или select, а элемент имеет kind={el_kind}"
    if action_type == "check" and el_kind != "checkbox":
        return f"check требует checkbox, а элемент имеет kind={el_kind}"
    if action_type == "upload" and el_kind != "file":
        return f"upload требует file, а элемент имеет kind={el_kind}"
    if action_type == "click" and el_kind != "button":
        return f"click требует button, а элемент имеет kind={el_kind}"
    if action_type == "upload" and not cv_path:
        return "нет файла для загрузки (cv_path не задан)"
    if action_type == "click" and el.get("foreign"):
        return f"клик уводит на чужой домен: {el.get('href') or ''}"
    return ""


def _normalize(text: str) -> str:
    return re.sub(r"[\s\u00a0]+", " ", (text or "").strip().strip(".,;:!?«»\"'")).lower()


MIN_SUBSTRING_MATCH = 4


def match_option(value: str, options: list[str]) -> str:
    """Подпись варианта из options, соответствующая ответу LLM. Пустая строка — не нашлось.

    Playwright требует ТОЧНОЙ подписи; LLM легко добавит точку в конце или сменит
    регистр, и строгий select_option висит до таймаута и роняет весь прогон.

    Порядок: точное совпадение → нормализованное → вхождение. Последняя ступень
    осторожная: короче MIN_SUBSTRING_MATCH символов не считается (иначе «Да»
    попадает в «Дальний Восток»), и годится только ОДИН кандидат — при двух
    вариант не угадывается, а отклоняется."""
    if not options:
        return value
    if value in options:
        return value
    norm = _normalize(value)
    if not norm:
        return ""
    for option in options:
        if _normalize(option) == norm:
            return option
    hits = []
    for option in options:
        opt = _normalize(option)
        if not opt:
            continue
        shorter = min(len(opt), len(norm))
        if shorter >= MIN_SUBSTRING_MATCH and (opt in norm or norm in opt):
            hits.append(option)
    return hits[0] if len(hits) == 1 else ""


async def _select(handle, el: dict, value: str) -> None:
    """Выбрать вариант в select. Нет совпадения — поле не трогаем: пусть шаг
    останется отказом, а не исключением, роняющим прогон."""
    label = match_option(value, el.get("options") or [])
    if not label:
        logger.warning(
            "webform: вариант «{}» не найден среди {} — поле «{}» пропущено",
            value[:60], el.get("options") or [], el["label"][:40],
        )
        return
    await handle.select_option(label=label)
    logger.info("webform: выбор «{}» ← {}", el["label"][:40], label[:60])


async def apply(page, action: dict, elements: list[dict], answer, cv_path=None) -> None:
    """Выполнить действие. Локатор строится тем же селектором и порядком, что снимок.

    `page` — фрейм, в котором живёт элемент (анкета часто внутри iframe), а метка
    `data-af-ref` в нём своя, сквозной номер ref для LLM тут не годится."""
    el = _by_ref(elements, action["ref"])
    if el is None:
        return
    handle = page.locator(f'[data-af-ref="{el.get("local", action["ref"])}"]')
    kind = action["action"]
    if kind == "fill":
        value = answer(el["label"], el.get("options") or [], "text")
        await handle.fill(value)
        logger.info("webform: поле «{}» ← {}", el["label"][:40], value[:60])
    elif kind == "choose":
        if el["kind"] == "select":
            value = answer(el["label"], el.get("options") or [], "choice")
            await _select(handle, el, value)
        else:
            # Радио: вариант уже выбран самим ref — спрашивать LLM нечего,
            # её ответ всё равно некуда применить (check() без значения).
            await handle.check()
            logger.info("webform: выбрал вариант «{}»", el["label"][:40])
    elif kind == "check":
        await handle.check()
        logger.info("webform: отметил «{}»", el["label"][:40])
    elif kind == "upload":
        await handle.set_input_files(str(cv_path))
        logger.info("webform: загрузил файл в «{}»", el["label"][:40])
    elif kind == "click":
        await handle.click()
        logger.info("webform: клик «{}»", el["label"][:40])
    await page.wait_for_timeout(1200)
