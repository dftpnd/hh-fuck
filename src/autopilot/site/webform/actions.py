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
    return {"action": action, "ref": ref, "value": str(data.get("value") or "")}


def _by_ref(elements: list[dict], ref: int) -> dict | None:
    for el in elements:
        if el.get("ref") == ref:
            return el
    return None


def validate(action: dict, elements: list[dict], origin: str, cv_path=None) -> str:
    """Пустая строка — действие исполнимо; иначе причина отказа (в лог и в промпт)."""
    kind = action["action"]
    if kind == "done":
        return ""
    el = _by_ref(elements, action["ref"])
    if el is None:
        return f"элемента ref={action['ref']} нет на странице"
    if kind == "upload" and not cv_path:
        return "нет файла для загрузки (cv_path не задан)"
    if kind == "click":
        target = el.get("origin") or origin
        if target.startswith("http") and not target.startswith(origin):
            return f"клик уводит на чужой origin: {target}"
    return ""


async def apply(page, action: dict, elements: list[dict], answer, cv_path=None) -> None:
    """Выполнить действие. Локатор строится тем же селектором и порядком, что снимок."""
    el = _by_ref(elements, action["ref"])
    if el is None:
        return
    handle = page.locator(
        "input,textarea,select,button,a,[role=button],[role=checkbox],[role=radio]"
    ).nth(action["ref"])
    kind = action["action"]
    if kind == "fill":
        value = answer(el["label"], el.get("options") or [], "text")
        await handle.fill(value)
        logger.info("webform: поле «{}» ← {}", el["label"][:40], value[:60])
    elif kind == "choose":
        value = answer(el["label"], el.get("options") or [], "choice")
        if el["kind"] == "select":
            await handle.select_option(label=value)
        else:
            await handle.check()
        logger.info("webform: выбор «{}» ← {}", el["label"][:40], value[:60])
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
