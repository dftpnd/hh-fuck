"""Заполнение произвольной (не-Google) формы LLM-агентом.

Сигнатура-близнец fill_google_form, чтобы роутер в chat_forms был тривиальным.
Скриншот тупика кладётся в shot_dir и уезжает пользователю в Telegram.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from loguru import logger

from . import guard
from .actions import apply as apply_action
from .agent import FormAgent
from .snapshot import COLLECT_JS, trim

_GOOGLE_HOSTS = ("forms.gle", "docs.google.com/forms")
_LOGIN_MARKERS = ("войдите", "вход в аккаунт", "sign in", "log in", "зарегистрируйтесь")
_CAPTCHA_MARKERS = ("captcha", "капча", "я не робот", "recaptcha")


def is_google_form(url: str) -> bool:
    """Google-форма идёт старым проверенным путём gform.py."""
    u = (url or "").lower()
    return any(h in u for h in _GOOGLE_HOSTS)


async def _gate_reason(page) -> str:
    """Логин/капча на странице — тупик по определению, дальше не лезем."""
    try:
        text = (await page.evaluate("()=>(document.body.innerText||'').toLowerCase()"))[:4000]
    except Exception:  # noqa: BLE001 — не смогли прочесть, гейта не утверждаем
        return ""
    if any(m in text for m in _CAPTCHA_MARKERS):
        return "на странице капча"
    if any(m in text for m in _LOGIN_MARKERS):
        return "форма требует входа или регистрации"
    return ""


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
    не уйдёт. Барьер держится на origin запрошенного url — тот же принцип, что и у
    проверки клика в actions.validate."""
    if brain is None:
        return {"status": "error", "filled": 0, "reason": "нет LLM", "shot": "", "url": url}
    page = await context.new_page()
    try:
        guard_box = None
        if not submit:
            guard_box = await guard.install(page, guard.origin_of(url))
        await page.bring_to_front()
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await page.wait_for_timeout(3000)
        gate = await _gate_reason(page)
        if gate:
            logger.warning("webform: {} — {}", gate, url)
            shot = await _shoot(page, shot_dir, tag)
            return {"status": "stuck", "filled": 0, "reason": gate, "shot": shot, "url": url}

        origin = guard.origin_of(page.url)
        if guard_box is not None:
            guard_box["origin"] = origin

        async def snap():
            return trim(await page.evaluate(COLLECT_JS))

        async def act(action, elements):
            await apply_action(page, action, elements, answer, cv_path)

        agent = FormAgent(brain, submit, origin, cv_path)
        result = await agent.run(snap, act)
        result["url"] = url
        result["shot"] = ""
        if result["status"] == "stuck":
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
