"""Жёсткая блокировка реальной отправки формы при submit=False.

_SUBMIT_WORDS в agent.py решает, какую кнопку считать отправкой, по подписи —
«Готово», OK или иконка без текста легко проскочат мимо словаря. Здесь другой
рубеж, не зависящий от разметки: submit-событие гасится в DOM, а исходящие
не-GET запросы к форме режутся на сетевом уровне через Playwright routing.
Решение «блокировать/пропустить» — чистая функция should_block_submission,
её можно проверить юнит-тестом без браузера; вокруг неё — тонкая обвязка Playwright.
"""
from __future__ import annotations

from urllib.parse import urlparse

INIT_SCRIPT = (
    "(() => {"
    "document.addEventListener('submit', function(e){ e.preventDefault(); e.stopPropagation(); }, true);"
    "HTMLFormElement.prototype.submit = function(){};"
    "})();"
)

_BLOCKED_RESOURCE_TYPES = ("document", "xhr", "fetch")


def origin_of(url: str) -> str:
    """scheme://host без пути. Пустая строка — если url не абсолютный."""
    parsed = urlparse(url or "")
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def should_block_submission(method: str, resource_type: str, url: str, origin: str) -> bool:
    """True — запрос похож на реальную отправку формы своего же origin и его нужно оборвать."""
    if not origin:
        return False
    if (method or "GET").upper() == "GET":
        return False
    if resource_type not in _BLOCKED_RESOURCE_TYPES:
        return False
    return origin_of(url) == origin


async def install(page, origin: str) -> dict:
    """Поставить защиту от реальной отправки на page. Звать только при submit=False,
    до навигации на форму.

    origin в момент установки известен лишь по запрошенному url — навигация ещё не
    случилась и может увести на другой хост (редирект). Возвращаемый box — общая
    ячейка: после goto вызывающий код обязан обновить box["origin"] по итоговому
    page.url, иначе последующие POST на настоящий origin формы проскочат мимо роутинга."""
    box = {"origin": origin}
    await page.add_init_script(INIT_SCRIPT)

    async def handler(route):
        request = route.request
        if should_block_submission(
            request.method, request.resource_type, request.url, box["origin"]
        ):
            await route.abort()
        else:
            await route.continue_()

    await page.route("**/*", handler)
    return box
