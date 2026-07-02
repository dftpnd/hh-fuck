"""Read-only диагностика структуры СООБЩЕНИЙ в открытом диалоге hh.

Открывает первый диалог, где есть входящие сообщения, и печатает по сообщениям:
data-qa, автор (наш/чужой по классам), текст и КАНДИДАТОВ на имя отправителя
(элементы с 'name'/'author'/'title' рядом, и любой текст «ИИ-помощник»).

Запуск (бот ОСТАНОВЛЕН): .venv/bin/python scripts/inspect_chat_messages.py
"""
from __future__ import annotations

import asyncio
import json

from autopilot.browser import BrowserSession
from autopilot.config import Settings


async def main() -> None:
    s = Settings()
    async with BrowserSession(s.browser_profile_dir, s.headless, s.browser_slow_mo_ms) as session:
        page = await session.page()
        await page.goto("https://hh.ru/chat", wait_until="domcontentloaded", timeout=40000)
        await page.wait_for_timeout(3500)
        # открыть первый диалог из списка
        cell = page.locator("[data-qa^='chatik-open-chat-']").first
        await cell.click()
        await page.wait_for_timeout(2500)
        data = await page.evaluate(
            r"""()=>{
              const out={hasAIhelper: /ИИ-помощник/i.test(document.body.innerText)};
              const conts=[...document.querySelectorAll("[data-qa^='chatik-chat-message-']:not([data-qa$='-text'])")].slice(0,6);
              out.messages=conts.map(c=>{
                const names=[...c.querySelectorAll("[class*='name'],[class*='author'],[class*='title'],[class*='sender']")]
                  .map(e=>({cls:e.className, text:(e.innerText||'').trim().slice(0,40)})).filter(x=>x.text);
                return {
                  dq:c.getAttribute('data-qa')||'',
                  mine: !!c.closest("[class*='message_my']"),
                  text:((c.querySelector("[data-qa='chat-bubble-text']")||{}).innerText||'').trim().slice(0,50),
                  names,
                  html:c.outerHTML.slice(0,700),
                };
              });
              // где встречается текст «ИИ-помощник» — покажем предка
              const walker=[...document.querySelectorAll('*')].find(e=>e.children.length===0 && /ИИ-помощник/i.test(e.innerText||''));
              out.aiHelperNode = walker ? {cls:walker.className, tag:walker.tagName,
                  parentCls:(walker.parentElement||{}).className||'',
                  html:(walker.parentElement||walker).outerHTML.slice(0,500)} : null;
              return out;
            }"""
        )
        print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
