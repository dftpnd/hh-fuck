"""Диагностика одного чата: почему бот его игнорит.

Открывает /chat/<id>, печатает все сообщения (автор мы/работодатель, имя автора,
дата-флаги, текст), есть ли кнопки быстрого ответа и доступно ли поле ввода,
и помечено ли последнее сообщение обработанным в БД (message_seen).

Запуск: .venv/bin/python scripts/inspect_one_chat.py <chat_id>
"""
from __future__ import annotations

import asyncio
import json
import sys

from autopilot.browser import BrowserSession
from autopilot.config import Settings
from autopilot.store import Store


async def main() -> None:
    chat_id = sys.argv[1] if len(sys.argv) > 1 else "5449168173"
    s = Settings()
    store = Store(s.db_path)
    async with BrowserSession(s.browser_profile_dir, s.headless, s.browser_slow_mo_ms) as session:
        page = await session.page()
        await page.goto(f"https://hh.ru/chat/{chat_id}?hhtmFrom=app",
                        wait_until="domcontentloaded", timeout=40000)
        await page.wait_for_timeout(3000)
        data = await page.evaluate(
            r"""()=>{
              const conts=[...document.querySelectorAll("[data-qa^='chatik-chat-message-']:not([data-qa$='-text'])")];
              let cur='';
              const msgs=conts.map(c=>{
                const d=c.querySelector("[class*='chat-date']"); if(d){const t=(d.innerText||'').trim(); if(t)cur=t;}
                const m=(c.getAttribute('data-qa')||'').match(/chatik-chat-message-(\d+)/);
                const t=c.querySelector("[data-qa='chat-bubble-text']")||c.querySelector("[data-qa$='-text']");
                const myClass=!!c.closest("[class*='message_my']");
                const icon=!!c.querySelector("[data-qa^='chat-bubble-icon']");
                // НОВАЯ логика (как в read_chat после фикса):
                const mine_new=!!c.querySelector("[class*='message_my'],[class*='chat-bubble_outgoing'],[class*='with-right-tail']");
                let nm=((c.querySelector("[class*='chat-bubble-author-name']")||{}).innerText||'').trim();
                if(!nm){const av=c.querySelector("[class*='magritte-avatar'][aria-label]"); if(av) nm=(av.getAttribute('aria-label')||'').trim();}
                // класс контейнера сообщения (для поиска настоящего признака «моё/чужое»)
                const bubble=c.querySelector("[class*='chat-bubble']");
                const bubbleCls=bubble?bubble.className:'';
                return {id:m?m[1]:'', mine_new, name:nm, date:cur,
                        text:((t&&t.innerText)||'').trim().slice(0,55)};
              }).filter(x=>x.id && x.text);
              // полный HTML первого и последнего сообщения — искать признак направления
              const rawHtml = conts.length ? {
                first: conts[0].outerHTML.slice(0,1400),
                last: conts[conts.length-1].outerHTML.slice(0,1400),
              } : {};
              const btns=[...document.querySelectorAll("[class*='buttons-wrapper'] button")].map(b=>(b.innerText||'').trim());
              const ta=document.querySelector("textarea[data-qa='chatik-new-message-text']");
              return {msgs, rawHtml, buttons:btns,
                      hasTextarea: !!ta, textareaDisabled: ta? ta.disabled : null,
                      bodyHasAIhelper: /ИИ-помощник/i.test(document.body.innerText)};
            }"""
        )
        last = data["msgs"][-1] if data["msgs"] else None
        print(json.dumps(data, ensure_ascii=False, indent=2))
        if last:
            print("\n=== ПОСЛЕДНЕЕ СООБЩЕНИЕ ===")
            print("id:", last["id"], "| автор:", "МЫ" if last["mine"] else "РАБОТОДАТЕЛЬ",
                  "| имя:", repr(last["name"]), "| дата:", last["date"])
            print("message_seen в БД:", store.message_seen(last["id"]))
    store.close()


if __name__ == "__main__":
    asyncio.run(main())
