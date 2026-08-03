"""Жёсткая блокировка реальной отправки формы при submit=False.

_SUBMIT_WORDS в agent.py решает, какую кнопку считать отправкой, по подписи —
«Готово», OK или иконка без текста легко проскочат мимо словаря. Здесь другой
рубеж, не зависящий от разметки: submit-событие гасится в DOM, а исходящие
не-GET запросы режутся на сетевом уровне через Playwright routing.

Origin запроса намеренно НЕ проверяется: карьерные страницы часто отправляют
анкету через сторонний ATS-виджет (Greenhouse, Lever, Workable, Formspree) —
это кросс-origin fetch/XHR, DOM submit-событие на него не сработает, а сверка
с origin формы такой запрос пропустит. Решение владельца проекта — «отправка
должна быть физически невозможна в браузере» — важнее точечности, поэтому в
dry-run режутся ВСЕ не-GET document/xhr/fetch, чужие в том числе. Осознанная
цена: аналитические маячки и несвязанные POST от SPA в dry-run тоже оборвутся
(sendBeacon — resource type ping/other — и websocket под фильтр не попадают,
их дозволительная лазейка отдельно не закрывается).

Решение «блокировать/пропустить» — чистая функция should_block_submission,
её можно проверить юнит-тестом без браузера; вокруг неё — тонкая обвязка Playwright.
"""
from __future__ import annotations

from urllib.parse import urlparse

from loguru import logger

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


def should_block_submission(method: str, resource_type: str) -> bool:
    """True — запрос похож на реальную отправку формы (любого origin) и его нужно оборвать."""
    if (method or "GET").upper() == "GET":
        return False
    return resource_type in _BLOCKED_RESOURCE_TYPES


async def install(page) -> None:
    """Поставить защиту от реальной отправки на page. Звать только при submit=False,
    до навигации на форму."""
    await page.add_init_script(INIT_SCRIPT)

    async def handler(route):
        request = route.request
        if should_block_submission(request.method, request.resource_type):
            logger.warning(
                "webform: dry-run — заблокировал {} {}", request.method, request.url
            )
            await route.abort()
        else:
            await route.continue_()

    await page.route("**/*", handler)
