"""Капча hh: детект по URL и ожидание ручного решения.

Общее для обоих путей, которые ходят по страницам вакансий: чтение при обогащении
(site.hh_fetch) и отклик (site.hh_listings). Зафлаганную сессию hh уводит редиректом
на служебный роут `hh.ru/account/captcha?backurl=<куда шли>` — дальше работать со
страницей бессмысленно, пока капчу не решат руками.
"""
from __future__ import annotations

from typing import Awaitable, Callable

from loguru import logger

POLL_SECONDS = 3.0
MAX_WAIT_SECONDS = 1800.0
URL_MARK = "/account/captcha"


def is_captcha(url: str) -> bool:
    """Капча hh, а не целевая страница.

    Признак — маркер в URL: не зависит от языка/вёрстки, виден сразу после навигации
    через page.url. Живая вакансия остаётся на `/vacancy/<id>`, форма отклика — на
    `/applicant/vacancy_response`."""
    return URL_MARK in (url or "")


async def wait_out_captcha(
    page,
    on_captcha: Callable[[], Awaitable[None]] | None = None,
    what: str = "работу",
) -> bool:
    """Держать страницу с капчей открытой и ждать, пока её решат вручную.

    Пока `page.url` на роуте капчи — она не решена. После решения hh сам редиректит
    по backurl, url уходит с роута — это сигнал «решено». Опрашиваем url, не
    перезагружая (перезагрузка сбросила бы решённую капчу). При входе зовём
    on_captcha (TG-пинг). Возвращает True, если капчу решили, False — если истёк
    таймаут-предохранитель."""
    logger.warning("🔒 hh показал капчу — реши её в открытой вкладке, жду тебя…")
    if on_captcha is not None:
        await on_captcha()
    waited = 0.0
    while waited < MAX_WAIT_SECONDS:
        await page.wait_for_timeout(int(POLL_SECONDS * 1000))
        waited += POLL_SECONDS
        if not is_captcha(page.url):
            logger.info("✅ Капча пройдена — продолжаю {}", what)
            await page.wait_for_load_state("domcontentloaded")
            return True
    logger.warning("Капча не решена за {:.0f}с — прекращаю {}", MAX_WAIT_SECONDS, what)
    return False
