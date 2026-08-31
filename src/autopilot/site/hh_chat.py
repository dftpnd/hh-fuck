"""Чат-операции hh (SRP: диалоги на https://hh.ru/chat).

Работает в ЕДИНСТВЕННОМ окне браузера. Фазы (чат / отклики) запускаются по отдельности
вручную (кнопками виджета), поэтому чат и отклики никогда не идут одновременно и делят
одно окно — отдельное окно под чат больше не нужно.
"""
from __future__ import annotations

import random
from datetime import datetime

from loguru import logger
from playwright.async_api import Page, TimeoutError as PWTimeout

from ..config import SiteConfig
from .base import ChatEntry, ChatMessage, ResponseNeedsQuestions
from .gform import fill_google_form
from .hh_selectors import Sel, age_days
from .webform import fill_web_form, is_google_form

# Чтение сообщений открытого диалога (вызывается дважды — «осадка», см. read_chat).
# Свежесть НЕ определяем: она проверяется на уровне списка (chat_rules.is_fresh по возрасту ячейки).
_READ_MSGS_JS = r"""()=>{
  const conts=document.querySelectorAll("[data-qa^='chatik-chat-message-']:not([data-qa$='-text'])");
  const out=[];
  conts.forEach(c=>{
    const m=(c.getAttribute('data-qa')||'').match(/chatik-chat-message-(\d+)/);
    const t=c.querySelector("[data-qa='chat-bubble-text']")||c.querySelector("[data-qa$='-text']");
    // «Наше» = message_my / chat-bubble_outgoing / правый хвост (ПОТОМКИ →
    // querySelector, не closest). Аватар как признак НЕ используем — он есть и у входящих.
    const mine=!!c.querySelector("[class*='message_my'],[class*='chat-bubble_outgoing'],[class*='with-right-tail']");
    let nm=((c.querySelector("[class*='chat-bubble-author-name']")||{}).innerText||'').trim();
    if(!nm){const av=c.querySelector("[class*='magritte-avatar'][aria-label]"); if(av) nm=(av.getAttribute('aria-label')||'').trim();}
    out.push({id:m?m[1]:'', text:(t&&t.innerText||'').trim(), mine, name:nm});
  });
  return out.filter(x=>x.id && x.text);
}"""


class HhChatOps:
    def __init__(self, main_page: Page, cfg: SiteConfig) -> None:
        self._main = main_page  # единственное окно браузера (общее с откликами)
        self._cfg = cfg

    async def _chat(self) -> Page:
        """Чат работает в том же единственном окне браузера (фаза чата запускается
        отдельно от откликов, поэтому окно не с кем делить)."""
        return self._main

    async def open_chat(self) -> None:
        page = await self._chat()
        await page.bring_to_front()
        await page.goto("https://hh.ru/chat", wait_until="domcontentloaded", timeout=40000)
        await page.wait_for_timeout(3500)  # SPA
        # Фильтром «только непрочитанные» управляет вызывающий (run_once — сперва ВКЛ
        # для приоритета непрочитанных; cleanup — ВЫКЛ). Здесь не трогаем, чтобы не
        # снимать уже выставленную пользователем галочку.

    async def set_unread_filter(self, on: bool) -> None:
        """Включить/выключить фильтр списка «только непрочитанные» (верх слева)."""
        page = await self._chat()
        checked = await page.evaluate(
            "()=>{const w=document.querySelector(\"[data-qa='chatik-checkbox-only-unread']\");"
            "if(!w)return null;const i=w.querySelector('input[type=checkbox]')||w;return !!i.checked;}"
        )
        if checked is None:
            return  # чекбокса нет (пустой список / другая раскладка)
        if bool(checked) != on:
            await page.locator(Sel.chat_unread_filter).first.click()
            await page.wait_for_timeout(1500)

    async def chat_ids(self) -> list[str]:
        return [e.id for e in await self.chat_list_entries()]

    async def chat_list_entries(self, recent_only: bool = False) -> list[ChatEntry]:
        page = await self._chat()
        # Список виртуализирован. recent_only=True — стоп, как только дошли до чата
        # старше 2 дней (свежие вверху, ниже все старее). False — до конца (для очистки).
        raw = await page.evaluate(
            r"""async (recentOnly)=>{
              const sleep=ms=>new Promise(r=>setTimeout(r,ms));
              const sel="[data-qa^='chatik-open-chat-']";
              const idOf=el=>{const m=(el.getAttribute('data-qa')||'').match(/chatik-open-chat-(\d+)/);return m?m[1]:null;};
              const whenOf=el=>((el.querySelector("[data-qa='chat-cell-creation-time']")||el.querySelector("[class*='time--']")||{}).innerText||'').trim();
              const isRecent=w=>{w=(w||'').toLowerCase();return w.includes(':')||w==='вчера';};
              const first=document.querySelector(sel);
              if(!first) return [];
              let sc=first.parentElement;
              while(sc && sc!==document.body){
                const s=getComputedStyle(sc);
                if(/(auto|scroll)/.test(s.overflowY) && sc.scrollHeight>sc.clientHeight+5) break;
                sc=sc.parentElement;
              }
              if(!sc||sc===document.body) sc=document.scrollingElement||document.documentElement;
              const seen=new Map();
              const collect=()=>document.querySelectorAll(sel).forEach(c=>{
                const id=idOf(c); if(!id||seen.has(id)) return;
                const q=s=>c.querySelector(s);
                const title=(q("[class*='title--']")||{}).innerText||'';
                const employer=(q("[class*='subtitle--']")||{}).innerText||'';
                const lastEl=q("[class*='last-message--'][class*='last-message-color']")||q("[class*='last-message--']");
                const status=(lastEl?lastEl.innerText:'')||'';
                const rejected=(lastEl?/color_red/.test(lastEl.className):false)||/отказ/i.test(status);
                seen.set(id,{id,title:title.trim(),employer:employer.trim(),status:status.trim(),when:whenOf(c),rejected});
              });
              const pastRecent=()=>{
                if(!recentOnly) return false;
                const cells=document.querySelectorAll(sel);
                const last=cells[cells.length-1];
                return last && !isRecent(whenOf(last));
              };
              collect();
              if(pastRecent()) return [...seen.values()];
              let prevSize=-1, stable=0;
              for(let i=0;i<150;i++){
                sc.scrollTop=sc.scrollHeight;
                await sleep(500);
                collect();
                if(pastRecent()) break;
                if(seen.size<=prevSize){ if(++stable>=4) break; } else { stable=0; }
                prevSize=seen.size;
              }
              return [...seen.values()];
            }""",
            recent_only,
        )
        today = datetime.now().date()
        entries = [
            ChatEntry(
                id=x["id"], title=x["title"], employer=x["employer"],
                status=x["status"], when_text=x["when"], rejected=bool(x["rejected"]),
                age_days=age_days(x["when"], today),
            )
            for x in raw
        ]
        logger.info("hh: собрано диалогов после прокрутки: {}", len(entries))
        return entries

    async def visible_chat_cells(self) -> list[ChatEntry]:
        """Карточки диалогов, СЕЙЧАС присутствующие в DOM (без прокрутки).

        Для инкрементального обхода: обрабатываем видимое, затем один шаг прокрутки.
        Список виртуализирован — за раз в DOM лишь окно карточек."""
        page = await self._chat()
        raw = await page.evaluate(
            r"""()=>{
              const sel="[data-qa^='chatik-open-chat-']";
              const whenOf=el=>((el.querySelector("[data-qa='chat-cell-creation-time']")||el.querySelector("[class*='time--']")||{}).innerText||'').trim();
              const out=[];
              document.querySelectorAll(sel).forEach(c=>{
                const m=(c.getAttribute('data-qa')||'').match(/chatik-open-chat-(\d+)/); if(!m) return;
                const q=s=>c.querySelector(s);
                const lastEl=q("[class*='last-message--'][class*='last-message-color']")||q("[class*='last-message--']");
                const status=(lastEl?lastEl.innerText:'')||'';
                out.push({
                  id:m[1],
                  title:((q("[class*='title--']")||{}).innerText||'').trim(),
                  employer:((q("[class*='subtitle--']")||{}).innerText||'').trim(),
                  status:status.trim(),
                  when:whenOf(c),
                  rejected:(lastEl?/color_red/.test(lastEl.className):false)||/отказ/i.test(status),
                });
              });
              return out;
            }"""
        )
        today = datetime.now().date()
        return [
            ChatEntry(
                id=x["id"], title=x["title"], employer=x["employer"],
                status=x["status"], when_text=x["when"], rejected=bool(x["rejected"]),
                age_days=age_days(x["when"], today),
            )
            for x in raw
        ]

    async def scroll_chat_list(self) -> bool:
        """Прокрутить список диалогов на один экран вниз. True — прокрутка сдвинулась
        (ниже могут быть новые карточки), False — низ списка достигнут."""
        page = await self._chat()
        moved = await page.evaluate(
            r"""()=>{
              const sel="[data-qa^='chatik-open-chat-']";
              const first=document.querySelector(sel); if(!first) return false;
              let sc=first.parentElement;
              while(sc && sc!==document.body){const s=getComputedStyle(sc);
                if(/(auto|scroll)/.test(s.overflowY)&&sc.scrollHeight>sc.clientHeight+5) break; sc=sc.parentElement;}
              if(!sc||sc===document.body) sc=document.scrollingElement||document.documentElement;
              const before=sc.scrollTop;
              sc.scrollTop=Math.min(before+sc.clientHeight*0.85, sc.scrollHeight);
              return sc.scrollTop>before+1;
            }"""
        )
        await page.wait_for_timeout(500)  # дать виртуализованному списку дорисоваться
        return bool(moved)

    async def read_chat(self, chat_id: str) -> list[ChatMessage]:
        page = await self._chat()
        cell = page.locator(f"[data-qa='chatik-open-chat-{chat_id}']").first
        if await cell.count() == 0:
            # Список мог остаться прокрученным вниз — верхняя ячейка ВЫГРУЖЕНА из DOM.
            if not await self._scroll_cell_into_view(page, chat_id):
                return []
            cell = page.locator(f"[data-qa='chatik-open-chat-{chat_id}']").first
        await page.bring_to_front()
        await cell.scroll_into_view_if_needed()
        await cell.click()
        await page.wait_for_timeout(2500)
        raw = await page.evaluate(_READ_MSGS_JS)
        # «Осадка»: сообщения работодателя иногда дорисовываются на 1–3 с ПОЗЖЕ клика.
        # Перечитываем и берём более полный тред — иначе прочитаем устаревший (без
        # нового вопроса), чат ошибочно уйдёт в idle и застрянет в кэше статусов.
        await page.wait_for_timeout(1500)
        raw2 = await page.evaluate(_READ_MSGS_JS)
        if len(raw2) > len(raw):
            raw = raw2
        return [
            ChatMessage(
                id=x["id"],
                author="me" if x["mine"] else "employer",
                text=x["text"],
                author_name=x["name"],
            )
            for x in raw
        ]

    async def can_send_text(self) -> bool:
        """Есть ли в открытом диалоге доступное поле ввода (видимо и не disabled)."""
        page = await self._chat()
        box = page.locator(Sel.chat_input).first
        try:
            await box.wait_for(state="visible", timeout=3000)
        except PWTimeout:
            return False
        try:
            return await box.is_enabled()
        except Exception:  # noqa: BLE001 — нет элемента/detached — считаем недоступным
            return False

    async def send_chat_reply(self, text: str) -> None:
        page = await self._chat()
        await page.bring_to_front()
        box = page.locator(Sel.chat_input).first
        await box.wait_for(state="visible", timeout=5000)
        await box.click()
        await box.press_sequentially(text, delay=random.randint(35, 90))  # анимация ввода
        await page.wait_for_timeout(random.randint(300, 900))
        await page.locator(Sel.chat_send).first.click()
        logger.info("hh: отправлен ответ в чат")

    async def chat_reply_options(self) -> list[str]:
        """Тексты кнопок быстрых ответов в открытом диалоге (напр. «Да», «Нет»).

        Нужны для фолбэка, когда бот-работодатель зациклился, игнорируя текст, и ждёт
        клика по варианту. Кнопки hh — magritte-button (mode-secondary), без data-qa."""
        page = await self._chat()
        return await page.evaluate(
            r"""()=>{
              const out=[];
              document.querySelectorAll("button[class*='magritte-button']").forEach(b=>{
                const t=(b.innerText||'').trim();
                if(t && t.length<=40 && /[a-zа-яё]/i.test(t) && /mode-secondary/.test(b.className))
                  out.push(t);
              });
              return [...new Set(out)];
            }"""
        )

    async def click_chat_option(self, text: str) -> bool:
        """Кликнуть кнопку быстрого ответа с указанным текстом. False — не нашли/не видно."""
        page = await self._chat()
        await page.bring_to_front()
        btn = page.get_by_role("button", name=text, exact=True).first
        try:
            await btn.wait_for(state="visible", timeout=3000)
        except PWTimeout:
            return False
        await btn.click()
        await page.wait_for_timeout(random.randint(400, 900))
        logger.info("hh: нажал кнопку «{}»", text)
        return True

    async def fill_form(self, url, answer, submit: bool, cv_path=None, brain=None,
                        shot_dir=None, tag: str = "form") -> dict:
        """Открыть форму в новой вкладке того же контекста и заполнить её."""
        if is_google_form(url):
            return await fill_google_form(self._main.context, url, answer, submit, cv_path)
        return await fill_web_form(
            self._main.context, url, answer, submit, cv_path, brain=brain,
            shot_dir=shot_dir, tag=tag,
        )

    async def leave_chat(self) -> None:
        """Выйти из СЕЙЧАС открытого диалога (меню «три точки» → «Покинуть чат»)."""
        await self._leave_open_dialog()

    async def leave_chat_by_id(self, chat_id: str) -> None:
        """Выйти из диалога ЧЕРЕЗ ИНТЕРФЕЙС: клик по ячейке → «…» → «Покинуть чат»."""
        page = await self._chat()
        await page.bring_to_front()
        found = await self._scroll_cell_into_view(page, chat_id)
        if not found:
            raise ResponseNeedsQuestions(f"hh: диалог {chat_id} не найден в списке")
        cell = page.locator(f"[data-qa='chatik-open-chat-{chat_id}']").first
        await cell.scroll_into_view_if_needed()
        await cell.click()
        await page.wait_for_timeout(1500)
        await self._leave_open_dialog()

    async def leave_stale_chats(self, max_age_days: int) -> dict:
        """Пройти список СВЕРХУ ВНИЗ и выйти из отказов + чатов старше max_age_days,
        кликая только по видимым ячейкам (без прыжков наверх). Возвращает {'left','failed'}."""
        page = await self._chat()
        await page.bring_to_front()
        today = datetime.now().date()
        base = {"maxAge": max_age_days, "ty": today.year, "tm": today.month, "td": today.day}

        find_js = r"""(a)=>{
          const skip=new Set(a.skip);
          const today=new Date(a.ty, a.tm-1, a.td);
          const age=(w)=>{ w=(w||'').trim(); if(!w||w.includes(':'))return 0;
            const p=w.split('.'); let d=+p[0],m=+p[1],
              y=p.length>=3?(+p[2]<100?2000+ +p[2]:+p[2]):a.ty;
            let dt=new Date(y,m-1,d); if(dt>today)dt=new Date(y-1,m-1,d);
            return Math.round((today-dt)/86400000); };
          for(const c of document.querySelectorAll("[data-qa^='chatik-open-chat-']")){
            const mm=(c.getAttribute('data-qa')||'').match(/chatik-open-chat-(\d+)/); if(!mm)continue;
            const id=mm[1]; if(skip.has(id))continue;
            const le=c.querySelector("[class*='last-message--'][class*='last-message-color']")||c.querySelector("[class*='last-message--']");
            const status=(le?le.innerText:'')||'';
            const rejected=(le?/color_red/.test(le.className):false)||/отказ/i.test(status);
            const w=((c.querySelector("[data-qa='chat-cell-creation-time']")||c.querySelector("[class*='time--']")||{}).innerText||'').trim();
            if(rejected || age(w)>a.maxAge){
              return {id, title:((c.querySelector("[class*='title--']")||{}).innerText||'').trim(),
                      employer:((c.querySelector("[class*='subtitle--']")||{}).innerText||'').trim(),
                      reason: rejected?'отказ':('старше '+a.maxAge+'д')};
            }
          }
          return null;
        }"""
        step_js = r"""()=>{
          const any=document.querySelector("[data-qa^='chatik-open-chat-']"); if(!any)return null;
          let sc=any.parentElement;
          while(sc&&sc!==document.body){const s=getComputedStyle(sc);
            if(/(auto|scroll)/.test(s.overflowY)&&sc.scrollHeight>sc.clientHeight+5)break; sc=sc.parentElement;}
          if(!sc||sc===document.body) sc=document.scrollingElement||document.documentElement;
          const before=sc.scrollTop;
          sc.scrollTop=Math.min(before+sc.clientHeight*0.85, sc.scrollHeight);
          return {before, after:sc.scrollTop, count:document.querySelectorAll("[data-qa^='chatik-open-chat-']").length};
        }"""

        await page.evaluate(step_js.replace("before+sc.clientHeight*0.85", "0"))  # в самый верх
        await page.wait_for_timeout(400)

        attempted: set[str] = set()
        left = failed = 0
        prev_count = -1
        no_progress = 0
        for _ in range(3000):  # жёсткий предохранитель
            target = await page.evaluate(find_js, {**base, "skip": list(attempted)})
            if target:
                cid = target["id"]
                attempted.add(cid)  # больше не пробуем этот id — против зацикливания
                try:
                    cell = page.locator(f"[data-qa='chatik-open-chat-{cid}']").first
                    await cell.scroll_into_view_if_needed()
                    await cell.click()
                    await page.wait_for_timeout(1200)
                    await self._leave_open_dialog()
                    left += 1
                    logger.info(
                        "🚪 вышел [{}] {}: {}", target["reason"],
                        target["employer"] or cid, (target["title"] or "")[:40],
                    )
                except Exception:  # noqa: BLE001 — не смогли выйти: пропускаем
                    failed += 1
                    logger.warning("hh: не смог выйти из чата {} — пропуск", cid)
                await page.wait_for_timeout(random.randint(1500, 3500))
                no_progress = 0
                continue
            step = await page.evaluate(step_js)  # целей в окне нет — прокрутить вниз
            await page.wait_for_timeout(500)
            if step is None:
                break
            progressed = step["after"] > step["before"] or step["count"] != prev_count
            prev_count = step["count"]
            if not progressed:
                if (no_progress := no_progress + 1) >= 3:
                    break  # низ списка и целей больше нет
            else:
                no_progress = 0
        logger.info("hh: очистка списка — вышел из {}, не удалось {}", left, failed)
        return {"left": left, "failed": failed}

    @staticmethod
    async def _scroll_cell_into_view(page: Page, chat_id: str) -> bool:
        """Прокрутить список сверху вниз, пока ячейка chat_id не окажется в DOM."""
        return await page.evaluate(
            r"""async (id)=>{
              const sleep=ms=>new Promise(r=>setTimeout(r,ms));
              const target=()=>document.querySelector(`[data-qa='chatik-open-chat-${id}']`);
              if(target()) return true;
              const any=document.querySelector("[data-qa^='chatik-open-chat-']");
              if(!any) return false;
              let sc=any.parentElement;
              while(sc && sc!==document.body){
                const s=getComputedStyle(sc);
                if(/(auto|scroll)/.test(s.overflowY) && sc.scrollHeight>sc.clientHeight+5) break;
                sc=sc.parentElement;
              }
              if(!sc||sc===document.body) sc=document.scrollingElement||document.documentElement;
              sc.scrollTop=0; await sleep(300);
              if(target()) return true;
              let prevCount=-1, stable=0;
              for(let i=0;i<150;i++){
                sc.scrollTop=Math.min(sc.scrollTop+sc.clientHeight*0.85, sc.scrollHeight);
                await sleep(400);
                if(target()) return true;
                const cnt=document.querySelectorAll("[data-qa^='chatik-open-chat-']").length;
                if(cnt<=prevCount){ if(++stable>=4) break; } else { stable=0; }
                prevCount=cnt;
              }
              return !!target();
            }""",
            chat_id,
        )

    async def _leave_open_dialog(self) -> None:
        """Выйти из открытого диалога: «три точки» → «Покинуть чат» (+ подтверждение)."""
        page = await self._chat()
        await page.bring_to_front()

        opened = await self._click_first_visible(page, Sel.chat_menu_button, timeout=2500)
        if not opened:
            opened = await page.evaluate(
                r"""()=>{
                  const hdr=document.querySelector("[data-qa^='chatik-chat-header'], [class*='chat-header']")||document;
                  const btns=[...hdr.querySelectorAll('button,[role=button]')];
                  const kebab=btns.reverse().find(b=>{
                    const t=(b.getAttribute('aria-label')||b.title||'').toLowerCase();
                    return t.includes('меню')||t.includes('ещё')||t.includes('еще')||t.includes('menu')||t.includes('more')
                      || b.querySelector('svg');
                  });
                  if(kebab){kebab.click();return true;}
                  return false;
                }"""
            )
        if not opened:
            raise ResponseNeedsQuestions("hh: не нашёл меню «три точки» в диалоге")
        await page.wait_for_timeout(700)

        left = False
        for _ in range(4):  # меню иногда дорисовывается не сразу
            left = await self._click_first_visible(page, Sel.chat_leave_item, timeout=800)
            if not left:
                left = await page.evaluate(
                    r"""()=>{
                      const items=[...document.querySelectorAll('button,a,[role=menuitem],[class*=menu] *')];
                      const it=items.find(e=>/выйти из чата|покинуть чат|выйти из диалога/i.test((e.innerText||'').trim()));
                      if(it){it.click();return true;}
                      return false;
                    }"""
                )
            if left:
                break
            await page.wait_for_timeout(500)
        if not left:
            raise ResponseNeedsQuestions("hh: не нашёл пункт «Покинуть чат»")
        await page.wait_for_timeout(600)

        await page.evaluate(  # подтверждение выхода, если появилось модальное окно
            r"""()=>{
              const btns=[...document.querySelectorAll('button,[role=button]')];
              const ok=btns.find(b=>/^(выйти|покинуть|да|подтвердить)$/i.test((b.innerText||'').trim()));
              if(ok)ok.click();
            }"""
        )
        await page.wait_for_timeout(800)
        logger.info("hh: вышел из чата")

    @staticmethod
    async def _click_first_visible(page: Page, selector: str, timeout: int) -> bool:
        """Кликнуть первый видимый элемент по CSS-селектору. False, если не нашли."""
        loc = page.locator(selector).first
        try:
            await loc.wait_for(state="visible", timeout=timeout)
        except Exception:  # noqa: BLE001
            return False
        try:
            await loc.click()
            return True
        except Exception:  # noqa: BLE001
            return False
