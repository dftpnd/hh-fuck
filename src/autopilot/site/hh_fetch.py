"""Лёгкое HTTP-чтение вакансии hh БЕЗ браузера (для обогащения пула).

Страница вакансии /vacancy/<id> отдаётся обычным GET (в отличие от api.hh.ru, который
за ddos-guard требует app-токен). Внутри страницы лежит `<template id="HH-Lux-InitialState">`
с JSON вакансии, откуда берём точную дату публикации (publicationDate, ISO) и полное
описание (description, HTML → текст). Если стейт не распарсился (смена вёрстки) —
фолбэк по DOM: блок data-qa='vacancy-description' и текст-якорь «Вакансия опубликована».
"""
from __future__ import annotations

import html
import json
import random
import re
from typing import Awaitable, Callable

import httpx
from loguru import logger
from playwright.async_api import BrowserContext, Error as PlaywrightError

from .hh_selectors import Sel, parse_publication_date, vacancy_id

# Похоже на настоящий десктоп-браузер: страница вакансии так отдаётся без вызова
# ddos-guard (проверено). api.hh.ru закрыт отдельно и здесь не используется.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru,en;q=0.9",
}
_STATE_RE = re.compile(
    r'<template[^>]*id="HH-Lux-InitialState"[^>]*>(.*?)</template>', re.S
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
# Фолбэк-скрейп описания: содержимое блока data-qa='vacancy-description'.
_DESC_RE = re.compile(
    r"data-qa=\"vacancy-description\"[^>]*>(.*?)</div>", re.S
)


def _html_to_text(raw_html: str) -> str:
    """HTML описания → плоский текст (снять теги, развернуть сущности, схлопнуть пробелы)."""
    text = _TAG_RE.sub(" ", raw_html or "")
    return _WS_RE.sub(" ", html.unescape(text)).strip()


# Ниже этой длины считаем «описание» из стейта ненастоящим (SEO/employer-сниппет) и
# идём в DOM-фолбэк. Полное JD всегда длиннее; короткие ключи description — не то.
_MIN_DESC_LEN = 200


def _collect(node, key: str, out: list, depth: int = 0) -> None:
    """Собрать ВСЕ значения по ключу key в произвольно вложенном JSON (стейт hh)."""
    if depth > 8:
        return
    if isinstance(node, dict):
        val = node.get(key)
        if val is not None and not isinstance(val, (dict, list)):
            out.append(val)
        for v in node.values():
            _collect(v, key, out, depth + 1)
    elif isinstance(node, list):
        for v in node:
            _collect(v, key, out, depth + 1)


def _state_employer(data) -> str:
    """Имя компании из стейта: vacancyView.company (visibleName — как на карточке)."""
    vv = data.get("vacancyView") if isinstance(data, dict) else None
    comp = vv.get("company") if isinstance(vv, dict) else None
    if not isinstance(comp, dict):
        return ""
    name = comp.get("visibleName") or comp.get("name") or ""
    return str(name).strip()


def parse_vacancy_page(raw: str) -> tuple[str, str, str]:
    """(описание-текст, дата ISO YYYY-MM-DD, имя компании) из HTML страницы вакансии.

    Сначала из встроенного JSON-стейта (надёжно, точная дата), затем фолбэк по DOM.
    Для описания берём САМОЕ ДЛИННОЕ значение ключа description (в стейте их несколько:
    короткие — SEO/про работодателя; полное JD заведомо длиннее). Пустые строки — если
    ничего не распознали."""
    body, published, employer = "", "", ""
    m = _STATE_RE.search(raw or "")
    if m:
        try:
            data = json.loads(html.unescape(m.group(1)))
            descs: list = []
            _collect(data, "description", descs)
            longest = max((d for d in descs if isinstance(d, str)), key=len, default="")
            if longest:
                body = _html_to_text(longest)
            pubs: list = []
            _collect(data, "publicationDate", pubs)
            for p in pubs:
                if isinstance(p, str) and len(p) >= 10:
                    published = p[:10]  # ISO-datetime → дата
                    break
            employer = _state_employer(data)
        except (ValueError, TypeError):
            logger.debug("hh_fetch: не разобрал HH-Lux-InitialState — фолбэк по DOM")
    # Фолбэк по DOM, если стейт не дал описание (или дал подозрительно короткое) / дату.
    if len(body) < _MIN_DESC_LEN:
        dm = _DESC_RE.search(raw or "")
        if dm:
            dom_body = _html_to_text(dm.group(1))
            if len(dom_body) > len(body):
                body = dom_body
    if not published:
        idx = (raw or "").find(Sel.publication_anchor)
        if idx >= 0:
            published = parse_publication_date(raw[idx : idx + 120])
    return body, published, employer


class HhFetcher:
    """HTTP-клиент для чтения вакансий hh без браузера. Использовать как async-контекст."""

    def __init__(self, timeout: float = 20.0) -> None:
        self._client = httpx.AsyncClient(
            headers=_HEADERS, timeout=timeout, follow_redirects=True
        )

    async def __aenter__(self) -> "HhFetcher":
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.aclose()

    async def fetch_vacancy(self, vid_or_url: str) -> tuple[str, str, str]:
        """(описание-текст, дата ISO, имя компании) для вакансии. Пустые строки — если не удалось."""
        vid = vid_or_url if str(vid_or_url).isdigit() else vacancy_id(vid_or_url)
        url = f"https://hh.ru/vacancy/{vid}"
        try:
            resp = await self._client.get(url)
        except httpx.HTTPError as e:
            logger.warning("hh_fetch: сеть/таймаут на {} — {}", url, e)
            return "", "", ""
        if resp.status_code != 200:
            logger.warning("hh_fetch: {} -> HTTP {}", url, resp.status_code)
            return "", "", ""
        return parse_vacancy_page(resp.text)


class VacancyUnavailable(Exception):
    """Вакансия недоступна всем (403/404 от hh на странице): снята/в архиве/удалена/ограничена.

    Это не транзиентная ошибка и не блок нас — живые вакансии в той же сессии
    отдаются 200. Ретраить бессмысленно: обогащение помечает такую вакансию
    unavailable и убирает из очереди."""

    def __init__(self, vid: str) -> None:
        super().__init__(vid)
        self.vid = vid


CAPTCHA_POLL_SECONDS = 3.0
CAPTCHA_MAX_WAIT_SECONDS = 1800.0
_CAPTCHA_URL_MARK = "/account/captcha"


def _is_captcha(url: str) -> bool:
    """Капча hh, а не страница вакансии.

    Зафлаганную сессию hh уводит редиректом на служебный роут
    `hh.ru/account/captcha?backurl=<вакансия>` (title «Confirm that you are not a
    robot»). Живая вакансия остаётся на `/vacancy/<id>`. Признак — маркер в URL:
    не зависит от языка/вёрстки, виден сразу после навигации через page.url."""
    return _CAPTCHA_URL_MARK in (url or "")


class BrowserFetcher:
    """Чтение вакансии hh через persistent-браузер (той же сессией, что scan/apply).

    hh закрыл страницу вакансии DDoS-Guard'ом — голый GET (HhFetcher) ловит 403.
    Реальный Chromium с прогретыми __ddg-куками проходит: открываем вакансию в
    новой вкладке, берём готовый HTML и парсим тем же parse_vacancy_page, что и
    HTTP-путь, затем вкладку закрываем. HTTP 403/404 здесь — не блок (живые вакансии
    в этой же сессии отдаются 200), а недоступная вакансия: кидаем VacancyUnavailable.

    Если сессию зафлагали и hh увёл на капчу (`/account/captcha`) — вкладку НЕ
    закрываем и не перескакиваем дальше, а держим её открытой и ждём, пока капчу
    решат вручную (см. _wait_out_captcha; при первой капче зовём on_captcha —
    TG-пинг), затем продолжаем той же, уже прогретой, сессией."""

    def __init__(
        self,
        context: BrowserContext,
        read_pause_ms: tuple[int, int] = (300, 900),
        on_captcha: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._context = context
        self._read_pause_ms = read_pause_ms
        self._on_captcha = on_captcha

    async def fetch_vacancy(self, vid_or_url: str) -> tuple[str, str, str]:
        """(описание-текст, дата ISO, имя компании) для вакансии. Пустые строки — если не удалось.

        VacancyUnavailable — если hh вернул 403/404 (вакансия недоступна всем)."""
        vid = vid_or_url if str(vid_or_url).isdigit() else vacancy_id(vid_or_url)
        url = f"https://hh.ru/vacancy/{vid}"
        page = await self._context.new_page()
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            if resp is not None and resp.status in (403, 404):
                raise VacancyUnavailable(vid)
            await page.wait_for_timeout(random.randint(*self._read_pause_ms))
            if _is_captcha(page.url):
                await self._wait_out_captcha(page)
            raw = await page.content()
        except PlaywrightError as e:
            logger.warning("hh_fetch(браузер): {} — {}", url, e)
            return "", "", ""
        finally:
            await page.close()
        return parse_vacancy_page(raw)

    async def _wait_out_captcha(self, page) -> None:
        """Держать вкладку с капчей открытой и ждать, пока её решат вручную.

        Пока `page.url` на `/account/captcha` — капча не решена. После решения hh сам
        редиректит по backurl обратно на вакансию, `page.url` уходит с роута капчи —
        это сигнал «решено». Опрашиваем url, не перезагружая (перезагрузка сбросила
        бы решённую капчу). Таймаут-предохранитель, чтобы не висеть вечно."""
        logger.warning("🔒 hh показал капчу — реши её в открытой вкладке, жду тебя…")
        if self._on_captcha is not None:
            await self._on_captcha()
        waited = 0.0
        while waited < CAPTCHA_MAX_WAIT_SECONDS:
            await page.wait_for_timeout(int(CAPTCHA_POLL_SECONDS * 1000))
            waited += CAPTCHA_POLL_SECONDS
            if not _is_captcha(page.url):
                logger.info("✅ Капча пройдена — продолжаю обогащение")
                await page.wait_for_load_state("domcontentloaded")
                return
        logger.warning(
            "Капча не решена за {:.0f}с — пропускаю вакансию", CAPTCHA_MAX_WAIT_SECONDS
        )
