"""Read-only диагностика ячеек списка диалогов hh: НИЖНИЕ (старые) чаты.

Скроллит список до конца и печатает последние ~12 ячеек: id, строки текста,
кандидаты на дату/время, и вторую строку (работодатель + статус/превью).
Ничего не кликает и не отправляет.

Запуск (бот ОСТАНОВЛЕН): .venv/bin/python scripts/inspect_chat_cells.py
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
        data = await page.evaluate(
            r"""async ()=>{
              const sleep=ms=>new Promise(r=>setTimeout(r,ms));
              const sel="[data-qa^='chatik-open-chat-']";
              let sc=document.querySelector(sel);
              sc=sc&&sc.parentElement;
              while(sc && sc!==document.body){const st=getComputedStyle(sc);
                if(/(auto|scroll)/.test(st.overflowY)&&sc.scrollHeight>sc.clientHeight+5)break; sc=sc.parentElement;}
              if(!sc||sc===document.body) sc=document.scrollingElement||document.documentElement;
              let last=-1,stable=0,total=0;
              for(let i=0;i<80;i++){sc.scrollTop=sc.scrollHeight; await sleep(400);
                total=document.querySelectorAll(sel).length;
                if(sc.scrollTop<=last){if(++stable>=3)break;}else stable=0; last=sc.scrollTop;}
              const cells=[...document.querySelectorAll(sel)];
              const tail=cells.slice(-12).map(c=>{
                const dq=c.getAttribute('data-qa')||'';
                const lines=(c.innerText||'').split('\n').map(x=>x.trim()).filter(Boolean);
                const time=c.querySelector("[class*='time']");
                const meta=c.querySelector("[data-qa='chat-cell-meta']");
                return {dq, lines,
                  time: time?{text:(time.innerText||'').trim(),title:time.getAttribute('title')||''}:null,
                  metaHtml: meta?meta.outerHTML.slice(0,400):'',
                  contentHtml: (c.querySelector("[class*='content']")||c).outerHTML.slice(0,900)};
              });
              return {rendered: cells.length, scrolledTo: last, tail};
            }"""
        )
        print("rendered:", data["rendered"], "scrolledTo:", data["scrolledTo"])
        print(json.dumps(data["tail"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
