"""Адаптер hh.ru (HeadHunter): авто-отклики на вакансии с сопроводительным.

Почему отдельный адаптер, а не ExampleSiteAdapter + config.yaml:
hh не описывается плоским набором «один селектор на элемент». Отклик — это
цепочка (кнопка → возможная модалка выбора резюме → сопроводительное → submit),
а id вакансии удобнее брать не хэшем, а реальным числом из URL /vacancy/<id>.

Селекторы hh опираются на атрибуты `data-qa` — их hh использует для
собственных автотестов, поэтому они стабильнее CSS-классов. Тем не менее hh
периодически меняет вёрстку и включает анти-бот/капчу: если отклики перестанут
проходить — первым делом сверьте `_SEL` с живым (залогиненным) DOM.

Чат (мессенджер работодателей) в этой версии не автоматизируется:
`read_incoming` возвращает пусто, поэтому ChatResponder просто ничего не делает.
"""
from __future__ import annotations

import random
import re
from datetime import date, datetime
from typing import Callable

from loguru import logger
from playwright.async_api import Page, TimeoutError as PWTimeout

from ..config import SiteConfig
from .base import AlreadyApplied, ChatEntry, ChatMessage, Listing, ResponseNeedsQuestions
from .gform import fill_google_form


def _age_days(when: str, today: date) -> int:
    """Возраст ячейки по тексту времени из списка: «17:48»→0, «24.06»/«24.06.25»→дни."""
    when = (when or "").strip()
    if not when or ":" in when:  # «HH:MM» = сегодня
        return 0
    parts = when.split(".")
    try:
        d, m = int(parts[0]), int(parts[1])
        if len(parts) >= 3:
            y = int(parts[2])
            y += 2000 if y < 100 else 0
        else:
            y = today.year
        dt = date(y, m, d)
        if dt > today:  # год не указан, а дата «в будущем» → это прошлый год
            dt = date(y - 1, m, d)
        return (today - dt).days
    except (ValueError, IndexError):
        return 0

# Реальный id вакансии из ссылки вида https://hh.ru/vacancy/12345678?...
_VACANCY_ID_RE = re.compile(r"/vacancy/(\d+)")


class _Sel:
    """Селекторы hh.ru (data-qa). Меняются редко, но проверяйте при поломке."""

    # --- страница поиска /search/vacancy ---
    card = "[data-qa='vacancy-serp__vacancy'], [data-qa='vacancy-serp__vacancy_premium']"
    card_title = "[data-qa='serp-item__title']"
    # Полного описания на карточке нет (оно на /vacancy/<id>) — body собираем
    # из видимого текста карточки, см. _card_summary.

    # --- страница вакансии /vacancy/<id> ---
    vacancy_description = "[data-qa='vacancy-description']"

    # --- форма отклика (страница /applicant/vacancy_response?vacancyId=<id>) ---
    # Идём на форму по прямому URL, а не кликаем «Откликнуться» на странице
    # вакансии: там кнопка vacancy-response-link-top матчит несколько элементов.
    response_url = "https://hh.ru/applicant/vacancy_response?vacancyId={vid}"
    # «Сопроводительное письмо / Добавить» — раскрывает поле ввода письма.
    letter_toggle = "[data-qa='vacancy-response-letter-toggle']"
    # textarea письма, появляется после клика по toggle.
    letter_input = "[data-qa='vacancy-response-popup-form-letter-input']"
    # Кнопка «Откликнуться» в форме — реальная отправка.
    letter_submit = "[data-qa='vacancy-response-submit-popup']"
    # Модалка «резюме не подходит под регион/другое резюме» — просто подтверждаем.
    relocation_confirm = "[data-qa='relocation-warning-confirm']"

    # Вопросы работодателя: блок задачи, текст вопроса, поле ответа (свободный текст)
    # и варианты выбора (радио) — каждый вариант это label[data-qa='cell'].
    task_block = "[data-qa='task-body']"
    task_question = "[data-qa='task-question']"
    task_option = "label[data-qa='cell']"

    # --- чат (https://hh.ru/chat) ---
    chat_unread_filter = "[data-qa='chatik-checkbox-only-unread']"
    chat_cell = "[data-qa^='chatik-open-chat-']"  # диалог в списке (id в суффиксе)
    chat_input = "textarea[data-qa='chatik-new-message-text']"
    chat_send = "[data-qa='chatik-do-send-message']"
    # Кнопки быстрого ответа (Да/Нет/…): <button> внутри div[class*='buttons-wrapper'].
    chat_quick_button = "[class*='buttons-wrapper'] button"
    # Меню «три точки» справа вверху открытого диалога и пункт «Покинуть чат».
    chat_menu_button = "[data-qa='chatik-chat-menu'], [data-qa*='kebab'], [data-qa*='menu-button']"
    chat_leave_item = "[data-qa='chatik-chat-menu-leave'], [data-qa*='leave']"


def _vacancy_id(url: str) -> str:
    m = _VACANCY_ID_RE.search(url)
    return m.group(1) if m else url


def _match_option(chosen: str, options: list[str]) -> int:
    """Индекс варианта, к которому относится ответ LLM. -1 если не сопоставили."""
    norm = lambda s: " ".join(s.lower().split())  # noqa: E731
    c = norm(chosen)
    for i, o in enumerate(options):
        if norm(o) == c:
            return i
    for i, o in enumerate(options):  # мягкое совпадение (вхождение)
        o_n = norm(o)
        if c and (c in o_n or o_n in c):
            return i
    return -1


class HhAdapter:
    def __init__(self, page: Page, cfg: SiteConfig) -> None:
        self._page = page
        self._cfg = cfg
        self._chat_page: Page | None = None  # отдельная вкладка под чат

    # --- чат (диалоги с работодателями на https://hh.ru/chat) ---
    async def _chat(self) -> Page:
        """Отдельное ОКНО браузера под чат (эмуляция человека), не вкладка.

        window.open в этом Chromium открывается вкладкой, поэтому создаём именно
        новое окно через CDP Target.createTarget(newWindow=true) и разводим его
        по экрану (справа от окна поиска вакансий).
        """
        if self._chat_page is not None and not self._chat_page.is_closed():
            return self._chat_page
        ctx = self._page.context
        try:
            cdp = await ctx.new_cdp_session(self._page)
            async with ctx.expect_page(timeout=10000) as info:
                await cdp.send(
                    "Target.createTarget", {"url": "about:blank", "newWindow": True}
                )
            self._chat_page = await info.value
            await self._position_chat_window()
        except Exception:  # noqa: BLE001 — откат на вкладку, если окно не создалось
            logger.warning("hh: отдельное окно чата не создалось — использую вкладку")
            self._chat_page = await ctx.new_page()
        return self._chat_page

    async def _position_chat_window(self) -> None:
        """Сдвигаем окно чата вправо, чтобы не перекрывало окно поиска."""
        try:
            cdp = await self._page.context.new_cdp_session(self._chat_page)
            win = await cdp.send("Browser.getWindowForTarget")
            await cdp.send(
                "Browser.setWindowBounds",
                {
                    "windowId": win["windowId"],
                    "bounds": {"left": 1300, "top": 0, "width": 1280, "height": 980},
                },
            )
        except Exception:  # noqa: BLE001 — позиционирование не критично
            pass

    async def open_chat(self) -> None:
        page = await self._chat()
        await page.bring_to_front()  # показать окно чата пользователю
        await page.goto("https://hh.ru/chat", wait_until="domcontentloaded", timeout=40000)
        await page.wait_for_timeout(3500)  # SPA
        # Фильтр «только непрочитанные» должен быть ВЫКЛЮЧЕН: «прочитано» ≠ «отвечено».
        checked = await page.evaluate(
            "()=>{const w=document.querySelector(\"[data-qa='chatik-checkbox-only-unread']\");"
            "if(!w)return null;const i=w.querySelector('input[type=checkbox]')||w;return !!i.checked;}"
        )
        if checked:
            await page.locator(_Sel.chat_unread_filter).first.click()
            await page.wait_for_timeout(1500)

    async def chat_ids(self) -> list[str]:
        return [e.id for e in await self.chat_list_entries()]

    async def chat_list_entries(self, recent_only: bool = False) -> list[ChatEntry]:
        page = await self._chat()
        # Список диалогов виртуализирован: без прокрутки в DOM только верхняя пачка
        # (~11 строк), нижние — не подгружены. Скроллим, накапливая карточки в Map по id.
        # recent_only=True — стоп, как только дошли до чата старше 2 дней (список
        # отсортирован свежими вверху, значит ниже все старее — незачем крутить весь
        # список из сотен диалогов). recent_only=False — до самого конца (для очистки).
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
              // Дошли ли до несвежих (последняя отрисованная ячейка старше 2 дней)?
              const pastRecent=()=>{
                if(!recentOnly) return false;
                const cells=document.querySelectorAll(sel);
                const last=cells[cells.length-1];
                return last && !isRecent(whenOf(last));
              };
              collect();
              if(pastRecent()) return [...seen.values()];
              // Стоп по числу собранных карточек: ленивая подгрузка тормозит, и
              // scrollTop «замирает» раньше, чем реально дошли до низа.
              let prevSize=-1, stable=0;
              for(let i=0;i<150;i++){
                sc.scrollTop=sc.scrollHeight;
                await sleep(500);
                collect();
                if(pastRecent()) break;  // дошли до старше 2 дней — ниже всё старее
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
                age_days=_age_days(x["when"], today),
            )
            for x in raw
        ]
        logger.info("hh: собрано диалогов после прокрутки: {}", len(entries))
        return entries

    async def read_chat(self, chat_id: str) -> list[ChatMessage]:
        page = await self._chat()
        cell = page.locator(f"[data-qa='chatik-open-chat-{chat_id}']").first
        if await cell.count() == 0:
            # Список мог остаться прокрученным вниз (chat_ids скроллит его целиком) —
            # верхняя ячейка тогда ВЫГРУЖЕНА из DOM (виртуализация). Подтягиваем её,
            # иначе read_chat вернёт пусто и чат молча пропустится.
            if not await self._scroll_cell_into_view(page, chat_id):
                return []
            cell = page.locator(f"[data-qa='chatik-open-chat-{chat_id}']").first
        await page.bring_to_front()
        await cell.scroll_into_view_if_needed()
        await cell.click()
        await page.wait_for_timeout(2000)
        raw = await page.evaluate(
            r"""()=>{
              const conts=document.querySelectorAll("[data-qa^='chatik-chat-message-']:not([data-qa$='-text'])");
              let curDate='';
              const out=[];
              conts.forEach(c=>{
                const d=c.querySelector("[class*='chat-date']");
                if(d){const dt=(d.innerText||'').trim(); if(dt) curDate=dt;}
                const m=(c.getAttribute('data-qa')||'').match(/chatik-chat-message-(\d+)/);
                const t=c.querySelector("[data-qa='chat-bubble-text']")||c.querySelector("[data-qa$='-text']");
                // «Наше» сообщение = пузырь message_my / chat-bubble_outgoing / правый
                // хвост (это ПОТОМКИ контейнера — нужен querySelector, не closest!).
                // Иконку/аватар как признак НЕ используем: аватар есть и у входящих
                // (ИИ-помощник), из-за чего раньше ВСЕ сообщения считались нашими и
                // чат с помощником игнорился.
                const mine=!!c.querySelector("[class*='message_my'],[class*='chat-bubble_outgoing'],[class*='with-right-tail']");
                const cd=curDate.toLowerCase();
                // Имя автора: подпись сообщения ЛИБО aria-label аватара (у ИИ-помощника
                // и рекрутёра надёжнее — подпись бывает только на первом в группе).
                let nm=((c.querySelector("[class*='chat-bubble-author-name']")||{}).innerText||'').trim();
                if(!nm){const av=c.querySelector("[class*='magritte-avatar'][aria-label]"); if(av) nm=(av.getAttribute('aria-label')||'').trim();}
                out.push({id:m?m[1]:'', text:(t&&t.innerText||'').trim(), mine, name:nm,
                          today: cd==='сегодня',
                          recent: cd==='сегодня'||cd==='вчера'});
              });
              return out.filter(x=>x.id && x.text);
            }"""
        )
        return [
            ChatMessage(
                id=x["id"],
                author="me" if x["mine"] else "employer",
                text=x["text"],
                today=x["today"],
                recent=x["recent"],
                author_name=x["name"],
            )
            for x in raw
        ]

    async def chat_quick_replies(self) -> list[str]:
        page = await self._chat()
        btns = page.locator(_Sel.chat_quick_button)
        n = await btns.count()
        out: list[str] = []
        for i in range(n):
            t = (await btns.nth(i).inner_text()).strip()
            if t:
                out.append(t)
        return out

    async def click_quick_reply(self, label: str) -> None:
        page = await self._chat()
        btns = page.locator(_Sel.chat_quick_button)
        n = await btns.count()
        texts = [(await btns.nth(i).inner_text()).strip() for i in range(n)]
        idx = _match_option(label, texts)
        if idx < 0:
            raise ResponseNeedsQuestions(f"чат: быстрый ответ '{label}' не найден среди {texts}")
        await page.bring_to_front()
        await btns.nth(idx).click()
        logger.info("hh: быстрый ответ в чат -> {}", texts[idx])

    async def can_send_text(self) -> bool:
        """Есть ли в открытом диалоге доступное поле ввода (видимо и не disabled).

        На закрытых/отказных диалогах hh либо убирает textarea, либо ставит
        disabled — в обоих случаях писать нельзя, и звать send_chat_reply смысла
        нет (он просто упадёт по таймауту).
        """
        page = await self._chat()
        box = page.locator(_Sel.chat_input).first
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
        box = page.locator(_Sel.chat_input).first
        await box.wait_for(state="visible", timeout=5000)
        await box.click()
        # печатаем по буквам (видимая «человеческая» анимация ввода)
        await box.press_sequentially(text, delay=random.randint(35, 90))
        await page.wait_for_timeout(random.randint(300, 900))
        await page.locator(_Sel.chat_send).first.click()
        logger.info("hh: отправлен ответ в чат")

    async def fill_form(self, url, answer, submit: bool, cv_path=None) -> dict:
        """Открыть Google-форму в новой вкладке (того же контекста) и заполнить её."""
        return await fill_google_form(self._page.context, url, answer, submit, cv_path)

    async def leave_chat(self) -> None:
        """Выйти из СЕЙЧАС открытого диалога (меню «три точки» → «Покинуть чат»)."""
        await self._leave_open_dialog()

    async def leave_chat_by_id(self, chat_id: str) -> None:
        """Выйти из диалога ЧЕРЕЗ ИНТЕРФЕЙС: клик по ячейке списка → «…» → «Покинуть чат».

        Как это сделал бы человек (видимо на экране). Список виртуализирован, поэтому
        сперва прокручиваем его, пока нужная ячейка не отрендерится, затем кликаем.
        """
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
        """Пройти список СВЕРХУ ВНИЗ и выйти из всех отказов + чатов старше max_age_days.

        Кликаем ТОЛЬКО по ячейкам, которые сейчас отрисованы (видны): находим первую
        подходящую в текущем окне списка → открываем → выходим (она исчезает) → снова
        ищем в текущем окне; если целей в окне нет — прокручиваем на экран вниз. Так нет
        прыжков наверх и повторного поиска каждой ячейки с нуля (виртуализация не мешает).
        Возвращает {'left': n, 'failed': m}.
        """
        page = await self._chat()
        await page.bring_to_front()
        today = datetime.now().date()
        base = {"maxAge": max_age_days, "ty": today.year, "tm": today.month, "td": today.day}

        # первый JS: первая видимая целевая ячейка (кроме skip) — {id,title,employer,reason} | null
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
        # второй JS: шаг прокрутки вниз, вернуть {before,after,count}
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

        # старт — в самый верх
        await page.evaluate(step_js.replace("before+sc.clientHeight*0.85", "0"))
        await page.wait_for_timeout(400)

        attempted: set[str] = set()
        left = failed = 0
        prev_count = -1
        no_progress = 0
        for _ in range(3000):  # жёсткий предохранитель
            target = await page.evaluate(find_js, {**base, "skip": list(attempted)})
            if target:
                cid = target["id"]
                attempted.add(cid)  # больше не пробуем этот id (успех/провал) — против зацикливания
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
            # целей в текущем окне нет — прокрутить вниз
            step = await page.evaluate(step_js)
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
        """Прокрутить список диалогов сверху вниз, пока ячейка chat_id не окажется в DOM."""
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
              // Стоп по «диалогов перестало прибавляться» (лаг ленивой подгрузки),
              // а не по scrollTop — иначе бросаем скролл, не докрутив до ячейки.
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
        """Выйти из СЕЙЧАС открытого диалога: «три точки» справа вверху → «Покинуть чат».

        Основной селектор кебаба — data-qa='chatik-chat-menu'; откат — поиск
        кнопки в шапке. Пункт и подтверждение ищем по видимому тексту.
        """
        page = await self._chat()
        await page.bring_to_front()

        # 1) Открыть меню «три точки». Пробуем известные data-qa, иначе — kebab
        #    в шапке диалога (кнопка/иконка справа вверху).
        opened = await self._click_first_visible(page, _Sel.chat_menu_button, timeout=2500)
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

        # 2) Пункт «Покинуть чат» (по data-qa-кандидатам, иначе по тексту). Меню
        #    иногда дорисовывается не сразу — пробуем несколько раз с паузой.
        left = False
        for _ in range(4):
            left = await self._click_first_visible(page, _Sel.chat_leave_item, timeout=800)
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

        # 3) Подтверждение выхода, если появилось модальное окно.
        await page.evaluate(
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

    # --- вакансии ---
    async def open_listings(self) -> None:
        await self._page.goto(self._cfg.listings_url, wait_until="domcontentloaded")

    async def read_listings(self) -> list[Listing]:
        """Собирает вакансии с нескольких страниц выдачи (hh пагинирует по ~20).

        Идём по страницам параметром &page=N до cfg.max_pages; останавливаемся
        раньше, если страница пустая (конец выдачи) или пошли дубли.
        """
        result: list[Listing] = []
        seen: set[str] = set()
        for p in range(max(1, self._cfg.max_pages)):
            await self._page.goto(self._page_url(p), wait_until="domcontentloaded")
            # Ждём, пока SERP дорисует карточки (hh подгружает их JS уже после
            # domcontentloaded). Без этого ожидания locator().all() может вернуть
            # пусто на ещё не отрисованной странице — и проход оборвётся на 1-й
            # странице с нулём вакансий («отклики прекратились»).
            try:
                await self._page.locator(_Sel.card).first.wait_for(
                    state="attached", timeout=15000
                )
            except PWTimeout:
                break  # карточек нет и через 15с — считаем, что выдача закончилась
            cards = await self._page.locator(_Sel.card).all()
            if not cards:
                break  # выдача закончилась
            new_on_page = 0
            for card in cards:
                listing = await self._extract_card(card)
                if listing is None or listing.id in seen:
                    continue
                seen.add(listing.id)
                result.append(listing)
                new_on_page += 1
            if new_on_page == 0:
                break  # только дубли — дальше смысла нет
            # человеческая пауза между перелистываниями
            await self._page.wait_for_timeout(random.randint(800, 2200))
        logger.debug("hh: собрано вакансий: {}", len(result))
        return result

    def _page_url(self, page_index: int) -> str:
        sep = "&" if "?" in self._cfg.listings_url else "?"
        return f"{self._cfg.listings_url}{sep}page={page_index}"

    async def _extract_card(self, card) -> Listing | None:
        title_link = card.locator(_Sel.card_title).first
        try:
            title = (await title_link.inner_text()).strip()
            href = (await title_link.get_attribute("href")) or ""
        except PWTimeout:
            return None  # карточка без ссылки (реклама и т.п.)
        if not href:
            return None
        body = await self._card_summary(card, title)
        return Listing(id=_vacancy_id(href), title=title, body=body, url=href)

    async def _card_summary(self, card, title: str) -> str:
        """Компактное описание из видимого текста карточки.

        Полного текста вакансии на выдаче hh нет (он на /vacancy/<id>). Берём то,
        что показывает карточка: зарплата, опыт, график, работодатель, локация —
        этого достаточно для оценки релевантности и сопроводительного письма.
        Устойчиво к смене data-qa, т.к. не завязано на конкретные атрибуты.
        """
        try:
            raw = await card.inner_text()
        except PWTimeout:
            return ""
        skip = {title, "Откликнуться", "Показать контакты", "Смотреть контакты"}
        lines = (ln.strip() for ln in raw.splitlines())
        parts = [ln for ln in lines if ln and ln not in skip]
        return " · ".join(dict.fromkeys(parts))  # dedupe, сохраняя порядок

    async def read_listing_details(self, listing: Listing) -> str:
        """Открывает вакансию в НОВОЙ вкладке, читает полное описание, закрывает.

        Так основная вкладка с выдачей остаётся на месте, а поведение выглядит
        по-человечески: открыл вакансию, «почитал», вернулся.
        """
        if not listing.url:
            return ""
        # Фокусируем окно поиска, чтобы новая вкладка открылась именно в нём,
        # а не в окне чата (new_page кладёт вкладку в активное окно).
        await self._page.bring_to_front()
        page = await self._page.context.new_page()
        try:
            await page.goto(listing.url, wait_until="domcontentloaded", timeout=30000)
            # «время на чтение» — случайная пауза, как у живого человека
            await page.wait_for_timeout(random.randint(1500, 4500))
            desc = page.locator(_Sel.vacancy_description).first
            if await desc.count() == 0:
                logger.warning("hh: описание не найдено для '{}'", listing.title)
                return ""
            return (await desc.inner_text()).strip()
        except PWTimeout:
            logger.warning("hh: не удалось открыть вакансию '{}'", listing.title)
            return ""
        finally:
            await page.close()

    async def respond_to_listing(
        self, listing: Listing, text: str, answer_question: Callable[[str], str]
    ) -> None:
        # Открываем форму отклика по прямому URL (id вакансии — уже в listing.id).
        vid = listing.id if listing.id.isdigit() else _vacancy_id(listing.url)
        await self._page.goto(
            _Sel.response_url.format(vid=vid), wait_until="domcontentloaded"
        )
        await self._page.wait_for_timeout(600)

        # Уже откликались на эту вакансию — hh не покажет форму (иначе ждали бы submit
        # 5с и падали в failed). Мягко пропускаем и фиксируем applied в БД.
        if await self._already_responded():
            logger.info("hh: на '{}' уже был отклик — пропускаю", listing.title)
            raise AlreadyApplied(listing.title)

        # Возможная модалка «другой регион/резюме» — подтверждаем, если появилась.
        await self._click_if_present(_Sel.relocation_confirm, timeout=2000)

        # Раскрываем поле сопроводительного («Добавить»).
        await self._click_if_present(_Sel.letter_toggle, timeout=3000)

        letter = self._page.locator(_Sel.letter_input).first
        try:
            await letter.wait_for(state="visible", timeout=5000)
            await letter.fill(text)
        except PWTimeout:
            # Поле письма не появилось — отправим отклик без сопроводительного.
            logger.warning(
                "hh: поле сопроводительного не появилось для '{}' — отклик без письма",
                listing.title,
            )

        # Вопросы работодателя (если есть) — заполняем перед отправкой.
        await self._fill_questions(listing, answer_question)

        submit = self._page.locator(_Sel.letter_submit).first
        await submit.wait_for(state="visible", timeout=5000)
        # Даём кнопке до ~3с включиться (валидация может быть асинхронной). Если
        # так и не активна — что-то не заполнили, безопаснее пропустить вакансию.
        for _ in range(6):
            if await submit.is_enabled():
                break
            await self._page.wait_for_timeout(500)
        else:
            raise ResponseNeedsQuestions(listing.title)

        await submit.click()
        logger.info("hh: отправлен отклик на '{}'", listing.title)

    async def _already_responded(self) -> bool:
        """На странице отклика видно, что мы уже откликались на эту вакансию."""
        try:
            return await self._page.evaluate(
                r"()=>/вы откликнулись|уже отклик|отклик отправлен|отклик уже отправлен/i"
                r".test(document.body.innerText||'')"
            )
        except Exception:  # noqa: BLE001
            return False

    async def _fill_questions(
        self, listing: Listing, answer_question: Callable[[str, list[str]], str]
    ) -> None:
        blocks = self._page.locator(_Sel.task_block)
        n = await blocks.count()
        if n == 0:
            return
        logger.info("hh: вопросов работодателя на '{}': {}", listing.title, n)
        for i in range(n):
            block = blocks.nth(i)
            question = await self._question_text(block)
            options = block.locator(_Sel.task_option)
            m = await options.count()

            # 1) выбор варианта (радио) — приоритетнее: в таких блоках рядом бывает
            #    скрытая textarea «другое», её заполнять не нужно.
            if m > 0:
                texts = [(await options.nth(j).inner_text()).strip() for j in range(m)]
                chosen = answer_question(question, texts)
                idx = _match_option(chosen, texts)
                if idx < 0:
                    raise ResponseNeedsQuestions(
                        f"{listing.title}: не выбран вариант для «{question[:40]}» (LLM: «{chosen[:40]}»)"
                    )
                await options.nth(idx).click()
                logger.info("hh: [выбор] «{}» -> «{}»", question[:55], texts[idx][:60])
                continue

            # 2) свободный текст (видимая textarea)
            textarea = block.locator("textarea").first
            if await textarea.count() > 0 and await textarea.is_visible():
                answer = answer_question(question, [])
                await textarea.fill(answer)
                logger.info("hh: [текст] «{}» -> «{}»", question[:55], answer[:80])
                continue

            raise ResponseNeedsQuestions(
                f"{listing.title}: неизвестный тип вопроса «{question[:40]}»"
            )

    async def _question_text(self, block) -> str:
        tq = block.locator(_Sel.task_question).first
        if await tq.count():
            return (await tq.inner_text()).strip()
        raw = (await block.inner_text()).strip()
        return raw.replace("Писать тут", "").strip()

    # --- helpers ---
    async def _click_if_present(self, selector: str, timeout: int) -> None:
        loc = self._page.locator(selector).first
        try:
            await loc.wait_for(state="visible", timeout=timeout)
            await loc.click()
        except PWTimeout:
            return
