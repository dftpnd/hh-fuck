"""Заполнение Google Forms через Playwright.

Открывает форму в новой вкладке, проходит по вопросам (текст/радио/чекбокс/список),
отвечает через переданный колбэк answer(question, options, kind) и (опционально)
жмёт «Отправить». Ответы за нас формирует вызывающий код (LLM+профиль) — здесь
только DOM-механика Google Forms.

ВНИМАНИЕ: селекторы Google Forms относительно стабильны, но верстка может меняться —
проверять на реальной (залогиненной) форме. Формы с обязательным входом в Google
работают только если профиль браузера залогинен в Google-аккаунт.
"""
from __future__ import annotations

from typing import Callable

from loguru import logger

_SUBMIT_TEXTS = ("отправить", "submit")
# Навигация по секциям многостраничной формы (кнопка «Далее»/«Продолжить»/«Next»).
_NEXT_TEXTS = ("далее", "продолжить", "next", "continue")
_MAX_PAGES = 20  # предохранитель от бесконечного цикла по секциям
_DONE_RE = "ваш ответ записан|ответ записан|your response has been recorded"


async def _button_by_text(page, texts: tuple[str, ...]):
    """True, если на странице есть кликабельная кнопка с одним из текстов (точное совпадение)."""
    return await page.evaluate(
        """(texts)=>{
          const els=[...document.querySelectorAll("[role=button], button, span")];
          return els.some(x=>texts.some(t=>((x.innerText||'').trim().toLowerCase())===t));
        }""",
        list(texts),
    )


async def _click_by_text(page, texts: tuple[str, ...]) -> bool:
    """Кликнуть первую кнопку с одним из текстов. False — если не нашли."""
    return await page.evaluate(
        """(texts)=>{
          const els=[...document.querySelectorAll("[role=button], button, span")];
          const b=els.find(x=>texts.some(t=>((x.innerText||'').trim().toLowerCase())===t));
          if(b){b.click();return true;} return false;
        }""",
        list(texts),
    )


async def _page_signature(page) -> str:
    """Отпечаток текущей секции (заголовки вопросов) — чтобы понять, сменилась ли страница
    после «Далее» (если required-поле не заполнено, Google Forms остаётся на месте)."""
    return await page.evaluate(
        """()=>[...document.querySelectorAll("[role=listitem] [role=heading]")]
             .map(h=>(h.innerText||'').trim()).join('|')"""
    )


def _match(choice: str, options: list[str]) -> int:
    """Индекс варианта, к которому относится ответ. -1 если не сопоставили."""
    norm = lambda s: " ".join((s or "").lower().split())  # noqa: E731
    c = norm(choice)
    for i, o in enumerate(options):
        if norm(o) == c:
            return i
    for i, o in enumerate(options):  # мягкое вхождение
        on = norm(o)
        if on and (on in c or c in on):
            return i
    return -1


async def _cv_attached(item) -> bool:
    """В поле файла уже есть прикреплённый файл (кнопка-чип с именем .pdf/.doc/.docx)."""
    for b in await item.query_selector_all("[role=button]"):
        t = ((await b.inner_text()) or "").strip().lower()
        if t.endswith((".pdf", ".doc", ".docx", ".rtf")):
            return True
    return False


async def _upload_cv(page, item, cv_path) -> bool:
    """Загрузить файл в поле Google Forms: «Добавить файл» → Drive-пикер → input[type=file].

    Успех определяем по появлению чипа с именем файла (диалог-пикер НЕ закрывается).
    Идемпотентно: если файл уже прикреплён — сразу True.
    """
    if await _cv_attached(item):
        return True
    # нажать именно «Добавить файл» (первая кнопка может быть чипом уже прикреплённого)
    add_btn = None
    for b in await item.query_selector_all("[role=button]"):
        t = ((await b.inner_text()) or "").strip().lower()
        if "добавить файл" in t or "add file" in t:
            add_btn = b
            break
    if not add_btn:
        btns = await item.query_selector_all("[role=button]")
        add_btn = btns[-1] if btns else None
    if not add_btn:
        return False
    await add_btn.click()

    file_input = None
    for _ in range(24):  # ждём Drive-пикер и файловый input в нём
        await page.wait_for_timeout(500)
        for fr in page.frames:
            if "docs.google.com/picker" in (fr.url or ""):
                try:
                    fi = await fr.query_selector("input[type=file]")
                except Exception:  # noqa: BLE001
                    fi = None
                if fi:
                    file_input = fi
                    break
        if file_input:
            break
    if not file_input:
        logger.warning("gform: не нашёл файловый input в Drive-пикере")
        return False
    await file_input.set_input_files(str(cv_path))
    for _ in range(40):  # ждём, пока появится чип с именем файла (загрузка завершилась)
        await page.wait_for_timeout(1000)
        if await _cv_attached(item):
            return True
    logger.warning("gform: файл не прикрепился вовремя")
    return False


async def _fill_page(page, answer, cv_path) -> tuple[int, int, int]:
    """Заполнить вопросы ТЕКУЩЕЙ секции формы. Возвращает (заполнено, полей-файлов, всего)."""
    items = await page.query_selector_all("[role=listitem]")
    filled = 0
    file_uploads = 0
    for it in items:
        head = await it.query_selector("[role=heading]")
        if not head:
            continue
        q = (await head.inner_text()).strip()
        if not q:
            continue

        radios = await it.query_selector_all("[role=radio]")
        checks = await it.query_selector_all("[role=checkbox]")
        listbox = await it.query_selector("[role=listbox]")
        text_input = await it.query_selector(
            "input[type=text], input[type=email], input[type=tel], textarea"
        )
        # Загрузка файла: нет обычных полей, но есть кнопка «Добавить файл»/«Add file».
        is_file = not (text_input or radios or checks or listbox) and bool(
            await it.query_selector("[role=button]")
        )
        if is_file:
            if cv_path and cv_path.exists() and await _upload_cv(page, it, cv_path):
                filled += 1
                logger.info("gform: загрузил CV в поле: {}", q[:50])
            else:
                file_uploads += 1
                logger.info("gform: поле файла без CV — пропуск: {}", q[:50])
            continue

        try:
            if radios:
                opts = [await r.get_attribute("aria-label") for r in radios]
                opts = [o for o in opts if o]
                idx = _match(answer(q, opts, "choice"), opts)
                if idx >= 0:
                    await radios[idx].click()
                    filled += 1
            elif listbox:
                await listbox.click()
                await page.wait_for_timeout(500)
                optels = await page.query_selector_all("[role=option]")
                opts = [(await o.inner_text()).strip() for o in optels]
                keep = [(o, e) for o, e in zip(opts, optels) if o and "выбер" not in o.lower()]
                idx = _match(answer(q, [o for o, _ in keep], "choice"), [o for o, _ in keep])
                if idx >= 0:
                    await keep[idx][1].click()
                    filled += 1
                else:
                    await page.keyboard.press("Escape")
            elif checks:
                opts = [await c.get_attribute("aria-label") for c in checks]
                opts = [o for o in opts if o]
                idx = _match(answer(q, opts, "choice"), opts)
                if idx >= 0:
                    await checks[idx].click()
                    filled += 1
            elif text_input:
                val = (answer(q, [], "text") or "").strip()
                if val:
                    await text_input.fill(val)
                    filled += 1
        except Exception:  # noqa: BLE001 — один вопрос не должен ронять всю форму
            logger.exception("gform: не смог заполнить вопрос: {}", q[:60])
    return filled, file_uploads, len(items)


async def fill_google_form(
    context, url: str, answer: Callable[[str, list[str], str], str], submit: bool,
    cv_path=None,
) -> dict:
    """Заполнить и (если submit) отправить Google-форму по ссылке url.

    answer(question, options, kind) -> str: kind='text' (свободный ответ) либо
    'choice' (выбрать один из options, вернуть текст варианта).
    Возвращает {'status': submitted|filled|submit_unconfirmed|login_required|
    no_fields|error, 'filled': N}.
    """
    page = await context.new_page()
    try:
        await page.bring_to_front()  # показать форму (headful)
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await page.wait_for_timeout(3000)
        if "accounts.google.com" in page.url:
            logger.warning("gform: форма требует входа в Google — {}", url)
            return {"status": "login_required", "filled": 0}

        # Многостраничная форма: заполняем секцию → «Далее» → … → последняя секция.
        total_filled = 0
        total_files = 0
        for pageno in range(1, _MAX_PAGES + 1):
            sig = await _page_signature(page)
            filled, files, n_items = await _fill_page(page, answer, cv_path)
            total_filled += filled
            total_files += files
            logger.info("gform: секция {}: заполнено {} из {}", pageno, filled, n_items)
            has_next = await _button_by_text(page, _NEXT_TEXTS)
            has_submit = await _button_by_text(page, _SUBMIT_TEXTS)
            if has_next and not has_submit:  # промежуточная секция — идём «Далее»
                if not await _click_by_text(page, _NEXT_TEXTS):
                    break
                await page.wait_for_timeout(1500)
                if await _page_signature(page) == sig:
                    logger.warning(
                        "gform: «Далее» не сменил секцию (вероятно, обязательное поле не "
                        "заполнено) — останавливаюсь на {}", url,
                    )
                    break
                continue
            break  # видна «Отправить» либо навигации нет — заполнение окончено

        logger.info("gform: всего заполнено полей {}", total_filled)
        filled = total_filled
        file_uploads = total_files
        if filled == 0 and not file_uploads:
            return {"status": "no_fields", "filled": 0}
        # Есть загрузка файла (обычно CV, обязательное) — авто-отправить нельзя:
        # заполнили текст, файл и отправку оставляем человеку.
        if file_uploads:
            logger.warning(
                "gform: в форме {} поле(й) загрузки файла — НЕ отправляю, заполни файл и "
                "отправь сам: {}", file_uploads, url,
            )
            return {"status": "needs_file", "filled": filled, "url": url}
        if not submit:
            logger.info("gform: отправка ОТКЛЮЧЕНА — форма заполнена, submit не нажат")
            return {"status": "filled", "filled": filled}

        clicked = await _click_by_text(page, _SUBMIT_TEXTS)
        if not clicked:
            logger.warning("gform: не нашёл кнопку «Отправить»")
            return {"status": "submit_unconfirmed", "filled": filled}
        # Успешная отправка ВЫЗЫВАЕТ НАВИГАЦИЮ на страницу подтверждения (/formResponse
        # «Ваш ответ записан»). Ждём её; переход = отправлено. Иначе — не отправилось.
        try:
            await page.wait_for_url("**/formResponse*", timeout=10000)
            logger.info("gform: submitted (переход на formResponse)")
            return {"status": "submitted", "filled": filled}
        except Exception:  # noqa: BLE001 — навигации по URL не было, проверим текст
            pass
        await page.wait_for_timeout(1500)
        try:
            done = await page.evaluate(
                f"()=>new RegExp('{_DONE_RE}','i').test(document.body.innerText||'')"
            )
        except Exception:  # noqa: BLE001 — контекст разрушен навигацией → отправилось
            logger.info("gform: submitted (контекст сменился навигацией)")
            return {"status": "submitted", "filled": filled}
        status = "submitted" if done else "submit_unconfirmed"
        logger.info("gform: {}", status)
        return {"status": status, "filled": filled}
    except Exception:  # noqa: BLE001
        logger.exception("gform: ошибка при заполнении формы {}", url)
        return {"status": "error", "filled": 0}
    finally:
        try:
            await page.close()
        except Exception:  # noqa: BLE001
            pass
