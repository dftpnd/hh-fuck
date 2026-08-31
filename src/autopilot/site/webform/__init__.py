"""Заполнение произвольной (не-Google) формы LLM-агентом.

Сигнатура-близнец fill_google_form, чтобы роутер в chat_forms был тривиальным.
Скриншот тупика кладётся в shot_dir и уезжает пользователю в Telegram.

Ссылки на сам hh сюда не пускаются вовсе (is_hh_url): агент работает в ЖИВОМ
залогиненном контексте пользователя, и «Заполните анкету: https://hh.ru/vacancy/…»
от работодателя означал бы, что LLM жмёт кнопки на hh от нашего имени.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from loguru import logger

from . import guard
from .actions import apply as apply_action
from .agent import FormAgent
from .snapshot import COLLECT_JS, has_fields, trim

_GOOGLE_HOSTS = ("forms.gle", "docs.google.com/forms")
_CAPTCHA_FRAME_MARKERS = ("recaptcha", "hcaptcha", "turnstile")
_HH_REFUSAL = "ссылка ведёт на hh — заполните вручную"
_PASSWORD_JS = (
    "()=>[...document.querySelectorAll('input[type=password]')].some(el=>{"
    "const r=el.getBoundingClientRect();"
    "return r.width>0 && r.height>0;})"
)


def is_google_form(url: str) -> bool:
    """Google-форма идёт старым проверенным путём gform.py."""
    u = (url or "").lower()
    return any(h in u for h in _GOOGLE_HOSTS)


def is_hh_url(url: str) -> bool:
    """Ссылка ведёт на сам hh (hh.ru или любой его поддомен)."""
    host = (urlparse(url or "").hostname or "").lower().rstrip(".")
    return host == "hh.ru" or host.endswith(".hh.ru")


def hh_refusal(url: str) -> dict:
    """Готовый ответ «на hh агента не пускаем» — пользователь получит обычный TG-пинг."""
    logger.warning("webform: {} — {}", _HH_REFUSAL, url)
    return {"status": "stuck", "filled": 0, "reason": _HH_REFUSAL, "shot": "", "url": url}


async def _gate_reason(page) -> str:
    """Объяснение тупика: капча или стена логина. Зовём ТОЛЬКО когда агент уже встал.

    Раньше это был предварительный гейт по тексту body — и слово «Войдите» в шапке
    карьерной страницы навсегда уводило чат в ручной режим. Теперь нужны твёрдые
    улики: iframe капчи среди page.frames (в body.innerText его и не видно) либо
    видимое поле пароля."""
    try:
        for frame in list(getattr(page, "frames", None) or []):
            frame_url = (getattr(frame, "url", "") or "").lower()
            if any(m in frame_url for m in _CAPTCHA_FRAME_MARKERS):
                return "на странице капча — пройдите её вручную"
    except Exception:  # noqa: BLE001 — не смогли осмотреть фреймы, гейта не утверждаем
        return ""
    try:
        if await page.evaluate(_PASSWORD_JS):
            return "форма требует входа или регистрации"
    except Exception:  # noqa: BLE001 — страница могла уже уехать, гейта не утверждаем
        return ""
    return ""


async def _visible_frames(page) -> list:
    """Главный фрейм плюс видимые iframe: анкету на карьерной странице часто
    встраивают в iframe, а в главном документе полей нет вовсе. Невидимые фреймы
    (виджеты чата, пиксели аналитики) отбрасываем — их поля агенту не нужны."""
    frames = list(getattr(page, "frames", None) or [])
    if not frames:
        return [page]
    keep = [frames[0]]
    for frame in frames[1:]:
        try:
            box = await (await frame.frame_element()).bounding_box()
        except Exception:  # noqa: BLE001 — фрейм мог уехать; лучше осмотреть, чем потерять
            box = None
        if box is None or (box.get("width", 0) > 0 and box.get("height", 0) > 0):
            keep.append(frame)
    return keep


async def collect_frames(page) -> tuple[list[dict], list]:
    """Снимок со всех фреймов страницы: сквозной ref для LLM, фрейм и его
    собственная метка — для клика. Возвращает элементы и список фреймов.

    Если поля нашлись ТОЛЬКО во вложенном фрейме — отдаём агенту один этот фрейм.
    Вокруг встроенной анкеты живёт целый лендинг с меню, футером и промо-поп-апом;
    оставь их в снимке — и агент посреди заполнения уходит по чужой ссылке, теряя
    уже введённое."""
    frames = await _visible_frames(page)
    snapshots: list[tuple] = []
    for frame in frames:
        try:
            raw = await frame.evaluate(COLLECT_JS)
        except Exception:  # noqa: BLE001 — недоступный фрейм не должен рушить снимок
            continue
        snapshots.append((frame, raw or []))
    embedded = [(frame, raw) for frame, raw in snapshots[1:] if has_fields(raw)]
    if embedded and not (snapshots and has_fields(snapshots[0][1])):
        snapshots = embedded
    elements: list[dict] = []
    used: list = []
    for frame, raw in snapshots:
        index = len(used)
        used.append(frame)
        for el in raw:
            el["local"] = el["ref"]
            el["frame"] = index
            el["ref"] = len(elements)
            elements.append(el)
    return elements, used


async def _shoot(page, shot_dir, tag: str) -> str:
    """Скриншот тупика. Пустая строка — если снять не удалось (не критично)."""
    if not shot_dir:
        return ""
    try:
        directory = Path(shot_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{tag}-{datetime.now():%Y%m%d-%H%M%S}.png"
        await page.screenshot(path=str(path), full_page=True)
        return str(path)
    except Exception:  # noqa: BLE001 — скриншот не должен ронять обработку формы
        logger.exception("webform: не смог снять скриншот")
        return ""


async def fill_web_form(context, url: str, answer, submit: bool, cv_path=None,
                        brain=None, shot_dir=None, tag: str = "form") -> dict:
    """Открыть url в новой вкладке и отдать страницу агенту.

    submit=False — до навигации ставим сетевой и DOM-барьер (guard.install): даже
    если агент всё-таки кликнет по кнопке без узнаваемой подписи, отправка физически
    не уйдёт. Барьер режет все не-GET document/xhr/fetch без разбора origin (см.
    guard.py — так же ловятся кросс-origin ATS-виджеты вроде Greenhouse/Lever);
    sendBeacon и websocket под фильтр не попадают — за пределами этого барьера."""
    if is_hh_url(url):
        return hh_refusal(url)
    if brain is None:
        return {"status": "error", "filled": 0, "reason": "нет LLM", "shot": "", "url": url}
    page = await context.new_page()
    try:
        if not submit:
            await guard.install(page)
        await page.bring_to_front()
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await page.wait_for_timeout(3000)

        frames: list = []

        async def snap():
            elements, frames[:] = await collect_frames(page)
            return trim(elements)

        async def act(action, elements):
            el = next((e for e in elements if e["ref"] == action["ref"]), None)
            index = (el or {}).get("frame")
            holder = frames[index] if index is not None and index < len(frames) else page
            await apply_action(holder, action, elements, answer, cv_path)

        agent = FormAgent(brain, submit, cv_path)
        result = await agent.run(snap, act)
        result["url"] = url
        result["shot"] = ""
        if result["status"] == "stuck":
            gate = await _gate_reason(page)
            if gate:
                result["reason"] = gate
            result["shot"] = await _shoot(page, shot_dir, tag)
        return result
    except Exception:  # noqa: BLE001
        logger.exception("webform: ошибка при заполнении формы {}", url)
        return {"status": "error", "filled": 0, "reason": "сбой браузера", "shot": "", "url": url}
    finally:
        try:
            await page.close()
        except Exception:  # noqa: BLE001
            pass
