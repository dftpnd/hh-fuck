# Заполнение произвольных форм LLM-агентом — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Автопилот заполняет и отправляет форму-анкету на произвольном сайте, отписывается работодателю в hh-чат и сообщает пользователю в Telegram; упёршись в тупик — останавливается и шлёт скриншот.

**Architecture:** Новый пакет `src/autopilot/site/webform/` с тремя слоями: снимок DOM (чистый JS), выполнение одного действия (Playwright), цикл «снимок → LLM → действие» (без Playwright, всё через инжектированные колбэки). `FormHandler` получает роутер: Google-хосты идут старым путём `gform.py`, остальные — новым. Уведомления добавляются в существующие `TelegramNotifier` и `OutcomeNotifier`.

**Tech Stack:** Python 3.11+, Playwright (async), OpenAI-совместимый клиент (`QwenBrain`, DeepSeek v4-flash), httpx, loguru, pytest.

## Global Constraints

- Спека: `docs/superpowers/specs/2026-08-03-arbitrary-form-agent-design.md`. Читать перед началом.
- Репозиторий `~/projects/work-autopilot`. Изменений в health-widget быть не должно.
- Ветка одна — `main`. Новых веток не создавать, worktree не заводить.
- Стиль репозитория: docstring'и модулей и нетривиальных функций на русском, сообщения логов на русском с эмодзи-префиксами как в соседнем коде. (Запрет комментариев из CLAUDE.md относится к health-widget, здесь не действует.)
- Тесты синхронные, корутины гоняются через `asyncio.run(...)`. `pytest-asyncio` в проекте нет и добавлять его не нужно.
- Запуск тестов: `cd ~/projects/work-autopilot && uv run pytest` (конфиг `addopts = "-q"`, `testpaths = ["tests"]`).
- Playwright в юнит-тестах не поднимаем совсем. Спека допускала тест `snapshot` через `page.set_content` под `skipif` — от него отказываемся: `COLLECT_JS` проверяется живьём CLI-командой из Task 8, а полутест под `skipif` в CI молча зелёный и потому бесполезен. Спека правится в Task 1.
- Потолок шагов агента: **25**. Потолок элементов в снимке: **60**. Потолок длины подписи: **120** символов.
- Разрешённые действия агента ровно: `fill`, `choose`, `check`, `upload`, `click`, `done`. Всё остальное игнорируется.
- Словарь статусов `fill_web_form`: `submitted`, `filled`, `stuck`, `error`. Это уточнение спеки (там сказано «словарь gform плюс поля `reason` и `shot`»): вместо россыпи `needs_file` / `login_required` / `no_fields` конкретика уезжает в текстовое поле `reason`, потому что вызывающий код всё равно склеивал их в одну ветку. Спека правится в Task 5.

---

### Task 1: Снимок страницы

**Files:**
- Create: `src/autopilot/site/webform/__init__.py` (пустой на этом шаге)
- Create: `src/autopilot/site/webform/snapshot.py`
- Test: `tests/test_webform_snapshot.py`

**Interfaces:**
- Consumes: ничего.
- Produces:
  - `MAX_ELEMENTS = 60`, `MAX_LABEL = 120`
  - `COLLECT_JS: str` — исходник JS-функции, которую `agent`/`fill_web_form` скармливают `page.evaluate`.
  - `def trim(elements: list[dict]) -> list[dict]` — обрезка сырого результата JS до лимитов.
  - `def render(elements: list[dict]) -> str` — человекочитаемый список для промпта LLM.
  - Формат элемента: `{"ref": int, "kind": str, "label": str, "options": list[str], "required": bool, "value": str, "origin": str}`, где `kind ∈ {"text","choice","checkbox","select","file","button"}`.

- [ ] **Step 1: Написать падающий тест**

```python
from autopilot.site.webform.snapshot import MAX_ELEMENTS, MAX_LABEL, render, trim


def _el(ref, **kw):
    base = {"ref": ref, "kind": "text", "label": f"поле {ref}", "options": [],
            "required": False, "value": "", "origin": "https://example.com"}
    base.update(kw)
    return base


def test_trim_cuts_to_max_elements():
    got = trim([_el(i) for i in range(MAX_ELEMENTS + 20)])
    assert len(got) == MAX_ELEMENTS
    assert [e["ref"] for e in got] == list(range(MAX_ELEMENTS))


def test_trim_cuts_long_labels():
    got = trim([_el(0, label="я" * (MAX_LABEL + 50))])
    assert len(got[0]["label"]) == MAX_LABEL


def test_trim_keeps_short_input_intact():
    src = [_el(0, kind="choice", options=["да", "нет"], required=True)]
    assert trim(src) == src


def test_render_lists_kind_label_and_options():
    text = render([_el(0, kind="choice", label="Опыт", options=["1 год", "5 лет"]),
                   _el(1, kind="button", label="Отправить")])
    assert "0" in text and "Опыт" in text and "1 год" in text
    assert "1" in text and "Отправить" in text
```

- [ ] **Step 2: Запустить тест, убедиться что падает**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_webform_snapshot.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'autopilot.site.webform'`

- [ ] **Step 3: Реализовать модуль**

Создать пустой `src/autopilot/site/webform/__init__.py` и `snapshot.py`:

```python
"""Снимок интерактивных элементов страницы для LLM-агента.

Не HTML, а плоский список видимых полей и кнопок с подписями — так вход в LLM
остаётся в пределах нескольких тысяч токенов даже на жирной странице. Индекс `ref`
действителен ровно один шаг: массив пересобирается на каждом снимке.
"""
from __future__ import annotations

MAX_ELEMENTS = 60
MAX_LABEL = 120

COLLECT_JS = r"""()=>{
  const vis=(el)=>{ const r=el.getBoundingClientRect();
    const s=getComputedStyle(el);
    return r.width>0 && r.height>0 && s.visibility!=='hidden' && s.display!=='none'; };
  const label=(el)=>{
    if(el.id){ const l=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if(l && l.innerText.trim()) return l.innerText.trim(); }
    const aria=el.getAttribute('aria-label'); if(aria) return aria.trim();
    const ph=el.getAttribute('placeholder'); if(ph) return ph.trim();
    const own=(el.innerText||'').trim(); if(own) return own;
    let p=el.parentElement, hops=0;
    while(p && hops<3){ const t=(p.innerText||'').trim(); if(t) return t; p=p.parentElement; hops++; }
    return (el.getAttribute('name')||'').trim();
  };
  const kindOf=(el)=>{
    const tag=el.tagName.toLowerCase();
    if(tag==='select') return 'select';
    if(tag==='textarea') return 'text';
    if(tag==='button' || el.getAttribute('role')==='button' || el.type==='submit') return 'button';
    if(tag==='a') return 'button';
    const t=(el.type||'text').toLowerCase();
    if(t==='file') return 'file';
    if(t==='checkbox') return 'checkbox';
    if(t==='radio') return 'choice';
    return 'text';
  };
  const sel="input,textarea,select,button,a,[role=button],[role=checkbox],[role=radio]";
  const out=[];
  for(const el of document.querySelectorAll(sel)){
    if(!vis(el)) continue;
    if(el.type==='hidden') continue;
    const kind=kindOf(el);
    let options=[];
    if(kind==='select') options=[...el.options].map(o=>(o.text||'').trim()).filter(Boolean);
    out.push({ref: out.length, kind: kind, label: label(el), options: options,
              required: !!el.required || el.getAttribute('aria-required')==='true',
              value: (el.value||'').toString().slice(0,80),
              origin: el.tagName.toLowerCase()==='a' ? (el.href||'') : location.origin});
  }
  return out;
}"""


def trim(elements: list[dict]) -> list[dict]:
    """Обрезать сырой снимок до лимитов промпта: число элементов и длина подписи."""
    out = []
    for el in elements[:MAX_ELEMENTS]:
        item = dict(el)
        item["label"] = (item.get("label") or "")[:MAX_LABEL]
        out.append(item)
    return out


def render(elements: list[dict]) -> str:
    """Список элементов в компактный текст для промпта LLM."""
    lines = []
    for el in elements:
        parts = [f"{el['ref']}: [{el['kind']}] {el['label']}"]
        if el.get("options"):
            parts.append("варианты: " + " | ".join(el["options"]))
        if el.get("required"):
            parts.append("обязательное")
        if el.get("value"):
            parts.append(f"уже введено: {el['value']}")
        lines.append("; ".join(parts))
    return "\n".join(lines)
```

- [ ] **Step 4: Запустить тесты, убедиться что проходят**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_webform_snapshot.py -v`
Expected: PASS, 4 теста

- [ ] **Step 5: Поправить раздел «Тестирование» в спеке**

В `docs/superpowers/specs/2026-08-03-arbitrary-form-agent-design.md` заменить буллет про
`snapshot.py` на:

```markdown
- `snapshot.py` — юнит-тестами покрыты только `trim` и `render` (лимиты и формат промпта).
  Сам `COLLECT_JS` браузерным тестом не покрывается: тест под `skipif` без Playwright в CI
  молча зелёный и ничего не гарантирует. JS проверяется живьём командой `autopilot fill-form`.
```

- [ ] **Step 6: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/site/webform/__init__.py src/autopilot/site/webform/snapshot.py \
        tests/test_webform_snapshot.py docs/superpowers/specs/2026-08-03-arbitrary-form-agent-design.md
git commit -m "feat(webform): снимок интерактивных элементов страницы"
```

---

### Task 2: Выполнение одного действия

**Files:**
- Create: `src/autopilot/site/webform/actions.py`
- Test: `tests/test_webform_actions.py`

**Interfaces:**
- Consumes: формат элемента из Task 1.
- Produces:
  - `ALLOWED = ("fill", "choose", "check", "upload", "click", "done")`
  - `def parse_action(raw: str) -> dict | None` — вытащить JSON из ответа LLM (в т.ч. из ```-блока), вернуть `{"action","ref","value"}` или `None`, если мусор или действие вне `ALLOWED`.
  - `def validate(action: dict, elements: list[dict], origin: str) -> str` — `""` если действие исполнимо, иначе текст причины отказа (несуществующий `ref`, уход с origin, `upload` без файла и т.п.).
  - `async def apply(page, action: dict, elements: list[dict], answer, cv_path) -> None` — выполнить действие на странице.

- [ ] **Step 1: Написать падающий тест**

```python
from autopilot.site.webform.actions import parse_action, validate


def _els():
    return [
        {"ref": 0, "kind": "text", "label": "Имя", "options": [], "required": True,
         "value": "", "origin": "https://ok.test"},
        {"ref": 1, "kind": "button", "label": "Отправить", "options": [], "required": False,
         "value": "", "origin": "https://ok.test"},
        {"ref": 2, "kind": "button", "label": "Наш телеграм", "options": [], "required": False,
         "value": "", "origin": "https://evil.test/tg"},
        {"ref": 3, "kind": "file", "label": "Резюме", "options": [], "required": True,
         "value": "", "origin": "https://ok.test"},
    ]


def test_parse_plain_json():
    assert parse_action('{"action":"fill","ref":0}') == {"action": "fill", "ref": 0, "value": ""}


def test_parse_json_in_code_fence():
    raw = 'Вот действие:\n```json\n{"action":"click","ref":1}\n```'
    assert parse_action(raw) == {"action": "click", "ref": 1, "value": ""}


def test_parse_rejects_garbage():
    assert parse_action("я не знаю что делать") is None


def test_parse_rejects_unknown_action():
    assert parse_action('{"action":"navigate","ref":0}') is None


def test_validate_ok():
    assert validate({"action": "fill", "ref": 0, "value": ""}, _els(), "https://ok.test") == ""


def test_validate_rejects_missing_ref():
    assert validate({"action": "fill", "ref": 99, "value": ""}, _els(), "https://ok.test") != ""


def test_validate_rejects_foreign_origin_click():
    reason = validate({"action": "click", "ref": 2, "value": ""}, _els(), "https://ok.test")
    assert "origin" in reason.lower() or "домен" in reason.lower()


def test_validate_rejects_upload_without_cv():
    reason = validate({"action": "upload", "ref": 3, "value": ""}, _els(), "https://ok.test",
                      cv_path=None)
    assert reason != ""


def test_validate_allows_upload_with_cv():
    assert validate({"action": "upload", "ref": 3, "value": ""}, _els(), "https://ok.test",
                    cv_path="/tmp/cv.pdf") == ""


def test_validate_allows_done_without_ref():
    assert validate({"action": "done", "ref": -1, "value": ""}, _els(), "https://ok.test") == ""
```

- [ ] **Step 2: Запустить тест, убедиться что падает**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_webform_actions.py -v`
Expected: FAIL — `ImportError: cannot import name 'parse_action'`

- [ ] **Step 3: Реализовать модуль**

```python
"""Разбор и выполнение ОДНОГО действия агента над страницей.

Агент решает только «куда» (ref) и «что сделать»; текст поля даёт колбэк answer —
тот же, что заполняет Google-формы. Здесь только валидация и DOM-механика.
"""
from __future__ import annotations

import json
import re

from loguru import logger

ALLOWED = ("fill", "choose", "check", "upload", "click", "done")
_JSON_RE = re.compile(r"\{.*?\}", re.DOTALL)


def parse_action(raw: str) -> dict | None:
    """JSON-действие из ответа LLM. None — мусор или действие вне ALLOWED."""
    m = _JSON_RE.search(raw or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    action = str(data.get("action") or "").strip().lower()
    if action not in ALLOWED:
        return None
    try:
        ref = int(data.get("ref", -1))
    except (ValueError, TypeError):
        ref = -1
    return {"action": action, "ref": ref, "value": str(data.get("value") or "")}


def _by_ref(elements: list[dict], ref: int) -> dict | None:
    for el in elements:
        if el.get("ref") == ref:
            return el
    return None


def validate(action: dict, elements: list[dict], origin: str, cv_path=None) -> str:
    """Пустая строка — действие исполнимо; иначе причина отказа (в лог и в промпт)."""
    kind = action["action"]
    if kind == "done":
        return ""
    el = _by_ref(elements, action["ref"])
    if el is None:
        return f"элемента ref={action['ref']} нет на странице"
    if kind == "upload" and not cv_path:
        return "нет файла для загрузки (cv_path не задан)"
    if kind == "click":
        target = el.get("origin") or origin
        if target.startswith("http") and not target.startswith(origin):
            return f"клик уводит на чужой origin: {target}"
    return ""


async def apply(page, action: dict, elements: list[dict], answer, cv_path=None) -> None:
    """Выполнить действие. Локатор строится тем же селектором и порядком, что снимок."""
    el = _by_ref(elements, action["ref"])
    if el is None:
        return
    handle = page.locator(
        "input,textarea,select,button,a,[role=button],[role=checkbox],[role=radio]"
    ).nth(action["ref"])
    kind = action["action"]
    if kind == "fill":
        value = answer(el["label"], el.get("options") or [], "text")
        await handle.fill(value)
        logger.info("webform: поле «{}» ← {}", el["label"][:40], value[:60])
    elif kind == "choose":
        value = answer(el["label"], el.get("options") or [], "choice")
        if el["kind"] == "select":
            await handle.select_option(label=value)
        else:
            await handle.check()
        logger.info("webform: выбор «{}» ← {}", el["label"][:40], value[:60])
    elif kind == "check":
        await handle.check()
        logger.info("webform: отметил «{}»", el["label"][:40])
    elif kind == "upload":
        await handle.set_input_files(str(cv_path))
        logger.info("webform: загрузил файл в «{}»", el["label"][:40])
    elif kind == "click":
        await handle.click()
        logger.info("webform: клик «{}»", el["label"][:40])
    await page.wait_for_timeout(1200)
```

- [ ] **Step 4: Запустить тесты, убедиться что проходят**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_webform_actions.py -v`
Expected: PASS, 10 тестов

- [ ] **Step 5: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/site/webform/actions.py tests/test_webform_actions.py
git commit -m "feat(webform): разбор и выполнение действия агента"
```

---

### Task 3: Цикл агента

**Files:**
- Create: `src/autopilot/site/webform/agent.py`
- Test: `tests/test_webform_agent.py`

**Interfaces:**
- Consumes: `snapshot.render`, `actions.parse_action`, `actions.validate`, `actions.ALLOWED`.
- Produces:
  - `MAX_STEPS = 25`
  - `SYSTEM_PROMPT: str`
  - `class FormAgent(brain, answer, submit, origin, cv_path=None, max_steps=MAX_STEPS)`
  - `async def run(self, snap, act) -> dict`, где `snap()` → `list[dict]` (корутина), `act(action, elements)` → `None` (корутина).
    Возвращает `{"status": "submitted"|"filled"|"stuck"|"error", "filled": int, "reason": str, "steps": int}`.

Ключ к тестируемости: `run` не знает про Playwright. Реальные `snap`/`act` — замыкания над страницей, они появятся в Task 4.

- [ ] **Step 1: Написать падающий тест**

```python
import asyncio

from autopilot.site.webform.agent import MAX_STEPS, FormAgent


class FakeBrain:
    def __init__(self, replies):
        self.replies = list(replies)
        self.asked = []

    def complete(self, system, user):
        self.asked.append(user)
        return self.replies.pop(0) if self.replies else '{"action":"done","ref":-1}'


class FakePage:
    """Снимок и журнал действий. Кнопка «Отправить» исчезает после клика."""

    def __init__(self):
        self.done_clicked = False
        self.acted = []

    async def snap(self):
        if self.done_clicked:
            return [{"ref": 0, "kind": "text", "label": "Спасибо, заявка принята",
                     "options": [], "required": False, "value": "", "origin": "https://ok.test"}]
        return [
            {"ref": 0, "kind": "text", "label": "Имя", "options": [], "required": True,
             "value": "", "origin": "https://ok.test"},
            {"ref": 1, "kind": "button", "label": "Отправить", "options": [], "required": False,
             "value": "", "origin": "https://ok.test"},
        ]

    async def act(self, action, elements):
        self.acted.append((action["action"], action["ref"]))
        if action["action"] == "click" and action["ref"] == 1:
            self.done_clicked = True


def _agent(brain, submit=True, **kw):
    return FormAgent(brain, answer=lambda q, o, k: "Максим", submit=submit,
                     origin="https://ok.test", **kw)


def test_fills_then_submits():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "submitted"
    assert res["filled"] == 1
    assert page.acted == [("fill", 0), ("click", 1)]


def test_no_submit_stops_before_click():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain, submit=False).run(page.snap, page.act))
    assert res["status"] == "filled"
    assert ("click", 1) not in page.acted


def test_step_limit_is_stuck():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":0}'] * (MAX_STEPS + 5))
    res = asyncio.run(_agent(brain, max_steps=3).run(page.snap, page.act))
    assert res["status"] == "stuck"
    assert "шаг" in res["reason"].lower()
    assert res["steps"] == 3


def test_garbage_json_retries_once_then_stuck():
    page = FakePage()
    brain = FakeBrain(["не знаю", "тоже не знаю"])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "stuck"
    assert len(brain.asked) == 2
    assert page.acted == []


def test_garbage_then_valid_continues():
    page = FakePage()
    brain = FakeBrain(["мусор", '{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "submitted"


def test_rejected_action_is_not_executed():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":42}', '{"action":"fill","ref":0}',
                       '{"action":"click","ref":1}', '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert ("fill", 42) not in page.acted
    assert res["status"] == "submitted"


def test_submit_clicked_only_once():
    page = FakePage()
    brain = FakeBrain(['{"action":"click","ref":1}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    asyncio.run(_agent(brain).run(page.snap, page.act))
    assert page.acted.count(("click", 1)) == 1


def test_empty_page_is_stuck():
    brain = FakeBrain([])

    async def snap():
        return []

    async def act(action, elements):
        raise AssertionError("действий быть не должно")

    res = asyncio.run(_agent(brain).run(snap, act))
    assert res["status"] == "stuck"
    assert "полей" in res["reason"].lower() or "элемент" in res["reason"].lower()
```

- [ ] **Step 2: Запустить тест, убедиться что падает**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_webform_agent.py -v`
Expected: FAIL — `ImportError: cannot import name 'FormAgent'`

- [ ] **Step 3: Реализовать модуль**

Промпт держим константой модуля, а не в `config.Prompts`: он описывает протокол действий, а не тон общения, и меняется вместе с кодом.

```python
"""Цикл LLM-агента: снимок → одно действие → снимок → … до отправки или тупика.

Про Playwright не знает ничего: страница приходит парой корутин snap/act, поэтому
цикл целиком проверяется юнит-тестами на фейках.
"""
from __future__ import annotations

from loguru import logger

from .actions import parse_action, validate
from .snapshot import render, trim

MAX_STEPS = 25

SYSTEM_PROMPT = (
    "Ты заполняешь анкету кандидата на сайте работодателя. На каждом шаге тебе дают "
    "нумерованный список интерактивных элементов страницы. Верни РОВНО один JSON-объект "
    "и ничего больше: {\"action\": \"...\", \"ref\": N}.\n"
    "Действия: fill — вписать текст в поле; choose — выбрать вариант; check — отметить "
    "галочку; upload — загрузить резюме в поле файла; click — нажать кнопку или ссылку "
    "(в том числе «Откликнуться», «Далее», «Отправить»); done — работа закончена.\n"
    "Текст полей придумывать не нужно: его подставит система, твоё дело — выбрать ref.\n"
    "Сначала заполни обязательные поля, потом жми отправку. Если формы на странице нет, "
    "нажми кнопку, которая к ней ведёт. Если делать нечего — done."
)
_SUBMIT_WORDS = ("отправить", "submit", "откликнуться", "подать", "send", "apply")


def _looks_like_submit(el: dict) -> bool:
    label = (el.get("label") or "").lower()
    return el.get("kind") == "button" and any(w in label for w in _SUBMIT_WORDS)


class FormAgent:
    def __init__(self, brain, answer, submit: bool, origin: str, cv_path=None,
                 max_steps: int = MAX_STEPS) -> None:
        self._brain = brain
        self._answer = answer
        self._submit = submit
        self._origin = origin
        self._cv_path = cv_path
        self._max_steps = max_steps

    async def run(self, snap, act) -> dict:
        """Крутить цикл до отправки/тупика. snap() -> элементы, act(action, элементы)."""
        filled = 0
        submitted = False
        misfires = 0
        hint = ""
        for step in range(1, self._max_steps + 1):
            elements = trim(await snap())
            if not elements:
                return self._result("stuck", filled, "на странице нет полей и кнопок", step)
            raw = self._brain.complete(system=SYSTEM_PROMPT, user=self._prompt(elements, hint))
            action = parse_action(raw)
            if action is None:
                misfires += 1
                if misfires > 1:
                    return self._result("stuck", filled, "агент не смог выбрать действие", step)
                hint = "Предыдущий ответ не был JSON. Верни ровно один JSON-объект."
                continue
            if action["action"] == "done":
                status = "submitted" if submitted else ("filled" if filled else "stuck")
                reason = "" if status != "stuck" else "агент закончил, ничего не заполнив"
                return self._result(status, filled, reason, step)
            target = next((e for e in elements if e["ref"] == action["ref"]), None)
            if action["action"] == "click" and target is not None and _looks_like_submit(target):
                if not self._submit:
                    return self._result("filled", filled, "отправка отключена (dry-run)", step)
                if submitted:
                    hint = "Форма уже отправлена. Верни done."
                    continue
            refusal = validate(action, elements, self._origin, self._cv_path)
            if refusal:
                logger.warning("webform: действие отклонено — {}", refusal)
                hint = f"Предыдущее действие отклонено: {refusal}. Выбери другое."
                continue
            await act(action, elements)
            hint = ""
            if action["action"] == "fill":
                filled += 1
            if action["action"] == "click" and target is not None and _looks_like_submit(target):
                submitted = True
        return self._result(
            "submitted" if submitted else "stuck", filled,
            f"исчерпан бюджет шагов ({self._max_steps})", self._max_steps,
        )

    def _prompt(self, elements: list[dict], hint: str) -> str:
        parts = ["Элементы страницы:", render(elements)]
        if hint:
            parts.append(hint)
        parts.append("Верни один JSON-объект с полями action и ref.")
        return "\n".join(parts)

    def _result(self, status: str, filled: int, reason: str, steps: int) -> dict:
        logger.info("webform: {} (полей {}, шагов {}) {}", status, filled, steps, reason)
        return {"status": status, "filled": filled, "reason": reason, "steps": steps}
```

- [ ] **Step 4: Запустить тесты, убедиться что проходят**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_webform_agent.py -v`
Expected: PASS, 8 тестов

- [ ] **Step 5: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/site/webform/agent.py tests/test_webform_agent.py
git commit -m "feat(webform): цикл агента с бюджетом шагов и предохранителями"
```

---

### Task 4: Точка входа `fill_web_form`

**Files:**
- Modify: `src/autopilot/site/webform/__init__.py`
- Modify: `src/autopilot/site/base.py:125-127` (комментарий к `fill_form` — сейчас говорит «Открыть Google-форму»)
- Modify: `src/autopilot/site/hh_chat.py:282-284` (`fill_form` получает роутер)
- Test: `tests/test_webform_entry.py`

**Interfaces:**
- Consumes: `FormAgent` (Task 3), `COLLECT_JS`/`trim` (Task 1), `actions.apply` (Task 2).
- Produces:
  - `async def fill_web_form(context, url, answer, submit, cv_path=None, brain=None, shot_dir=None, tag="form") -> dict`
    → `{"status": "submitted"|"filled"|"stuck"|"error", "filled": int, "reason": str, "shot": str, "url": str}`
  - `def is_google_form(url: str) -> bool` — роутер по хосту, живёт здесь, используется в Task 5.
  - `SiteAdapter.fill_form(url, answer, submit, cv_path=None, brain=None, shot_dir=None)` — сигнатура получает `brain` и `shot_dir`.

`shot_dir` идёт **аргументом вызова**, а не полем адаптера: конструктор `HhSite` (`hh.py:21`)
создаёт `HhChatOps` (`hh_chat.py:40`), и протаскивание каталога через две сигнатуры ради
одного скриншота не окупается. Каталог знает `FormHandler` (Task 5), он его и передаёт.

- [ ] **Step 1: Написать падающий тест**

```python
from autopilot.site.webform import is_google_form


def test_google_hosts_route_to_gform():
    assert is_google_form("https://forms.gle/abc123")
    assert is_google_form("https://docs.google.com/forms/d/e/xyz/viewform")


def test_other_hosts_are_not_google():
    assert not is_google_form("https://global-generations.com/careers/jobs/fullstack")
    assert not is_google_form("https://forms.yandex.ru/u/123/")
    assert not is_google_form("")
```

- [ ] **Step 2: Запустить тест, убедиться что падает**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_webform_entry.py -v`
Expected: FAIL — `ImportError: cannot import name 'is_google_form'`

- [ ] **Step 3: Реализовать точку входа**

`src/autopilot/site/webform/__init__.py`:

```python
"""Заполнение произвольной (не-Google) формы LLM-агентом.

Сигнатура-близнец fill_google_form, чтобы роутер в chat_forms был тривиальным.
Скриншот тупика кладётся в shot_dir и уезжает пользователю в Telegram.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from loguru import logger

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
    """Открыть url в новой вкладке и отдать страницу агенту."""
    if brain is None:
        return {"status": "error", "filled": 0, "reason": "нет LLM", "shot": "", "url": url}
    page = await context.new_page()
    try:
        await page.bring_to_front()
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await page.wait_for_timeout(3000)
        gate = await _gate_reason(page)
        if gate:
            logger.warning("webform: {} — {}", gate, url)
            shot = await _shoot(page, shot_dir, tag)
            return {"status": "stuck", "filled": 0, "reason": gate, "shot": shot, "url": url}

        origin = f"{urlparse(page.url).scheme}://{urlparse(page.url).netloc}"

        async def snap():
            return trim(await page.evaluate(COLLECT_JS))

        async def act(action, elements):
            await apply_action(page, action, elements, answer, cv_path)

        agent = FormAgent(brain, answer, submit, origin, cv_path)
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
```

- [ ] **Step 4: Прокинуть `brain` через адаптер**

В `src/autopilot/site/base.py` заменить строки 125-127:

```python
    # Заполнить форму по ссылке: Google-форма — детерминированным парсером, любая
    # другая — LLM-агентом (brain). answer(q, options, kind) даёт значение поля,
    # cv_path грузится в поля файла, submit=False — заполнить, но не отправлять,
    # shot_dir — куда класть скриншот тупика.
    async def fill_form(self, url, answer, submit: bool, cv_path=None, brain=None,
                        shot_dir=None) -> dict: ...
```

В `src/autopilot/site/hh_chat.py` заменить метод `fill_form` (строки 282-284):

```python
    async def fill_form(self, url, answer, submit: bool, cv_path=None, brain=None,
                        shot_dir=None) -> dict:
        """Открыть форму в новой вкладке того же контекста и заполнить её."""
        if is_google_form(url):
            return await fill_google_form(self._main.context, url, answer, submit, cv_path)
        return await fill_web_form(
            self._main.context, url, answer, submit, cv_path, brain=brain,
            shot_dir=shot_dir,
        )
```

Импорт в шапку `hh_chat.py`: `from .webform import fill_web_form, is_google_form`.
Конструкторы `HhSite`/`HhChatOps` не трогаем — каталог приходит аргументом.

Такую же сигнатуру (`brain=None, shot_dir=None`) добавить в
`src/autopilot/site/example_site.py:81`, иначе фейковый адаптер разойдётся с протоколом.

- [ ] **Step 5: Запустить тесты, убедиться что проходят**

Run: `cd ~/projects/work-autopilot && uv run pytest -q`
Expected: PASS, весь набор (новые + существующие)

- [ ] **Step 6: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/site/webform/__init__.py src/autopilot/site/base.py \
        src/autopilot/site/hh_chat.py src/autopilot/site/example_site.py \
        tests/test_webform_entry.py
git commit -m "feat(webform): точка входа fill_web_form и роутер google/прочее"
```

---

### Task 5: Роутер и исходы в `FormHandler`

**Files:**
- Modify: `src/autopilot/tasks/chat_forms.py`
- Modify: `docs/superpowers/specs/2026-08-03-arbitrary-form-agent-design.md` (уточнить словарь статусов)
- Test: `tests/test_form_outcomes.py`

**Interfaces:**
- Consumes: `fill_form(url, answer, submit, cv_path, brain, shot_dir)` (Task 4).
- Produces: `FormHandler.handle(chat_id, form_url, entry=None) -> str` — статусы `form_done` | `form_manual` | `retry`; `FormHandler.__init__` получает два новых kwarg'а: `notifier=None` и `shot_dir=None` (оба в хвост, после `profile`).

Таблица исходов (из спеки):

| status от адаптера | hh-чат | Telegram | возврат | метим `form:<chat_id>` |
|---|---|---|---|---|
| `submitted` | «Заполнил форму, спасибо.» | пинг об успехе | `form_done` | да |
| `filled` (dry-run) | нет | нет | `form_done` | да |
| `needs_file`, `submit_unconfirmed` (google) | нет | пинг-тупик | `form_manual` | да |
| `stuck` | нет | пинг-тупик со скриншотом | `form_manual` | да |
| `login_required`, `no_fields`, `error`, прочее | нет | нет | `retry` | нет |

- [ ] **Step 1: Написать падающий тест**

```python
import asyncio
from dataclasses import dataclass

from autopilot.store import Store
from autopilot.tasks.chat_forms import FormHandler


@dataclass
class Entry:
    id: str = "777"
    title: str = "Fullstack-разработчик"
    employer: str = "Маяк"
    status: str = ""
    when_text: str = "15:18"
    rejected: bool = False


class FakeAdapter:
    def __init__(self, result):
        self.result = result
        self.sent = []
        self.can_send = True

    async def fill_form(self, url, answer, submit, cv_path=None, brain=None, shot_dir=None):
        return self.result

    async def can_send_text(self):
        return self.can_send

    async def send_chat_reply(self, text):
        self.sent.append(text)


class FakeNotifier:
    def __init__(self):
        self.ok = []
        self.stuck = []

    async def notify_form_submitted(self, entry, form_url, filled):
        self.ok.append((form_url, filled))

    async def notify_form_stuck(self, entry, form_url, reason, shot):
        self.stuck.append((form_url, reason, shot))


class FakeBrain:
    def complete(self, system, user):
        return "Максим"


class Prompts:
    chat_system = "sys"


def _handler(tmp_path, adapter, notifier, submit=True):
    store = Store(tmp_path / "db.sqlite")
    handler = FormHandler(adapter, FakeBrain(), store, Prompts(), form_submit=submit,
                          profile="fullstack", notifier=notifier)
    return handler, store


def _run(tmp_path, result, submit=True):
    adapter = FakeAdapter(result)
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier, submit)
    try:
        status = asyncio.run(handler.handle("777", "https://x.test/f", Entry()))
        seen = store.message_seen("form:777")
    finally:
        store.close()
    return status, seen, adapter, notifier


def test_submitted_writes_chat_and_pings(tmp_path):
    status, seen, adapter, notifier = _run(
        tmp_path, {"status": "submitted", "filled": 4, "reason": "", "shot": ""})
    assert status == "form_done"
    assert seen is True
    assert adapter.sent and "форму" in adapter.sent[0].lower()
    assert notifier.ok == [("https://x.test/f", 4)]
    assert notifier.stuck == []


def test_dry_run_filled_is_silent(tmp_path):
    status, seen, adapter, notifier = _run(
        tmp_path, {"status": "filled", "filled": 2, "reason": "", "shot": ""}, submit=False)
    assert status == "form_done"
    assert seen is True
    assert adapter.sent == []
    assert notifier.ok == [] and notifier.stuck == []


def test_stuck_pings_with_shot_and_stays_silent_in_chat(tmp_path):
    status, seen, adapter, notifier = _run(
        tmp_path, {"status": "stuck", "filled": 1, "reason": "на странице капча",
                   "shot": "/tmp/s.png"})
    assert status == "form_manual"
    assert seen is True
    assert adapter.sent == []
    assert notifier.stuck == [("https://x.test/f", "на странице капча", "/tmp/s.png")]


def test_error_retries_without_marking(tmp_path):
    status, seen, adapter, notifier = _run(
        tmp_path, {"status": "error", "filled": 0, "reason": "сбой браузера", "shot": ""})
    assert status == "retry"
    assert seen is False
    assert notifier.ok == [] and notifier.stuck == []


def test_second_call_is_deduped(tmp_path):
    adapter = FakeAdapter({"status": "submitted", "filled": 1, "reason": "", "shot": ""})
    notifier = FakeNotifier()
    handler, store = _handler(tmp_path, adapter, notifier)
    try:
        asyncio.run(handler.handle("777", "https://x.test/f", Entry()))
        asyncio.run(handler.handle("777", "https://x.test/f", Entry()))
    finally:
        store.close()
    assert len(notifier.ok) == 1
    assert len(adapter.sent) == 1
```

- [ ] **Step 2: Запустить тест, убедиться что падает**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_form_outcomes.py -v`
Expected: FAIL — `TypeError: FormHandler.__init__() got an unexpected keyword argument 'notifier'`

- [ ] **Step 3: Переписать `handle` в `chat_forms.py`**

В `__init__` добавить два kwarg'а в хвост сигнатуры: `notifier=None` → `self._notify`,
`shot_dir=None` → `self._shot_dir`. Метод `handle`:

```python
    async def handle(self, chat_id: str, form_url: str, entry=None) -> str:
        """Заполнить (и, если разрешено, отправить) форму. Один раз на чат. Возвращает
        наш статус чата: form_done | form_manual | retry."""
        key = f"form:{chat_id}"
        if self._store.message_seen(key):
            return "form_done"  # эту форму в этом чате уже обрабатывали
        logger.info("📝 Чат {}: нашёл форму {} — заполняю", chat_id, form_url)
        res = await self._adapter.fill_form(
            form_url, self._answer, self._form_submit, self._cv_path,
            brain=self._brain, shot_dir=self._shot_dir,
        ) or {}
        status = res.get("status")
        filled = res.get("filled", 0)
        if status in ("submitted", "filled"):
            self._store.mark_message(key)
            logger.info("📝 Форма в чате {}: {} (полей {})", chat_id, status, filled)
            if status == "submitted":  # реально отправлена — отписываемся в чат и в TG
                self._store.log_event(self._profile, "form_filled")
                await self._notify_filled(chat_id)
                await self._ping_submitted(entry, form_url, filled)
            return "form_done"
        if status in ("stuck", "needs_file", "submit_unconfirmed"):
            self._store.mark_message(key)  # заполнили, но доделать вручную
            reason = res.get("reason") or status
            logger.warning(
                "⚠️ Форма в чате {}: заполнил, но нужно доделать самому ({}): {}",
                chat_id, reason, form_url,
            )
            await self._ping_stuck(entry, form_url, reason, res.get("shot", ""))
            return "form_manual"
        if status == "login_required":
            logger.warning(
                "⚠️ Форма требует входа в Google — залогиньтесь: `autopilot login-google`. {}",
                form_url,
            )
        else:
            logger.warning("Форма {} в чате {}: {}", form_url, chat_id, status)
        return "retry"  # временный сбой — переоткроем в следующий проход

    async def _ping_submitted(self, entry, form_url: str, filled: int) -> None:
        if self._notify is None or entry is None:
            return
        await self._notify.notify_form_submitted(entry, form_url, filled)

    async def _ping_stuck(self, entry, form_url: str, reason: str, shot: str) -> None:
        if self._notify is None or entry is None:
            return
        await self._notify.notify_form_stuck(entry, form_url, reason, shot)
```

- [ ] **Step 4: Поправить спеку под фактический словарь статусов**

В `docs/superpowers/specs/2026-08-03-arbitrary-form-agent-design.md`, раздел «2. Пакет
`site/webform/`», заменить абзац про возвращаемый `dict` на:

```markdown
Возвращает `dict` со `status` из набора `submitted` | `filled` | `stuck` | `error`, плюс
`filled` (число полей), `reason` (текстовая причина тупика) и `shot` (путь к скриншоту).
Конкретика тупика (логин, капча, файл без `cv_path`, лимит шагов, пустая страница) живёт
в `reason`, а не в отдельных статусах: вызывающий код всё равно сводит их в одну ветку
`form_manual`. Статусы `gform` (`needs_file`, `submit_unconfirmed`, `login_required`,
`no_fields`) остаются как есть — их отдаёт старый путь, и `FormHandler` разбирает оба набора.
```

- [ ] **Step 5: Запустить тесты, убедиться что проходят**

Run: `cd ~/projects/work-autopilot && uv run pytest -q`
Expected: PASS

- [ ] **Step 6: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/tasks/chat_forms.py tests/test_form_outcomes.py \
        docs/superpowers/specs/2026-08-03-arbitrary-form-agent-design.md
git commit -m "feat(forms): исходы формы — чат, TG-пинг, статус и дедуп"
```

---

### Task 6: Широкий детект ссылки в чате

**Files:**
- Modify: `src/autopilot/tasks/chat_rules.py` (новая функция `find_form_link_in`)
- Modify: `src/autopilot/tasks/chat.py:201-204`
- Test: `tests/test_chat_form_detect.py`

**Interfaces:**
- Consumes: существующая `find_form_link(text)`.
- Produces: `def find_form_link_in(messages: list[ChatMessage]) -> str | None` — идёт по сообщениям с конца, пропускает `author == "me"`, возвращает первую найденную ссылку.

Зачем: `find_form_url` принимала список сообщений, `find_form_link` — текст одного. Прямая подстановка потеряла бы форму, присланную не последним сообщением.

- [ ] **Step 1: Написать падающий тест**

```python
from dataclasses import dataclass

from autopilot.tasks.chat_rules import find_form_link_in


@dataclass
class Msg:
    id: str = "m1"
    author: str = "employer"
    text: str = ""
    author_name: str = "Лев"


def test_finds_non_google_form_by_intent_word():
    msgs = [Msg(text="Здравствуйте!"),
            Msg(text="нужно заполнить анкету по ссылке: "
                     "https://global-generations.com/careers/jobs/fullstack")]
    assert find_form_link_in(msgs) == "https://global-generations.com/careers/jobs/fullstack"


def test_finds_link_not_in_last_message():
    msgs = [Msg(text="анкета: https://forms.yandex.ru/u/1/"),
            Msg(text="ждём вас")]
    assert find_form_link_in(msgs) == "https://forms.yandex.ru/u/1/"


def test_skips_our_own_messages():
    msgs = [Msg(author="me", text="моя анкета: https://forms.gle/mine")]
    assert find_form_link_in(msgs) is None


def test_prefers_latest_employer_link():
    msgs = [Msg(text="анкета: https://forms.gle/old"),
            Msg(text="нет, вот новая анкета: https://forms.gle/new")]
    assert find_form_link_in(msgs) == "https://forms.gle/new"


def test_plain_chat_has_no_form():
    assert find_form_link_in([Msg(text="расскажите про опыт")]) is None
```

- [ ] **Step 2: Запустить тест, убедиться что падает**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_chat_form_detect.py -v`
Expected: FAIL — `ImportError: cannot import name 'find_form_link_in'`

- [ ] **Step 3: Реализовать**

В `chat_rules.py` после `find_form_link`:

```python
def find_form_link_in(messages) -> str | None:
    """Ссылка на анкету в треде: идём с конца, свои сообщения пропускаем.
    Шире, чем find_form_url: ловит не только Google-формы."""
    for m in reversed(list(messages or [])):
        if getattr(m, "author", "") == "me":
            continue
        link = find_form_link(getattr(m, "text", "") or "")
        if link:
            return link
    return None
```

В `chat.py` заменить блок на строках 201-204:

```python
        # Форма-анкета — приоритетно (могут прислать даже в «Собеседовании»/от человека).
        form_url = chat_rules.find_form_link_in(messages)
        if form_url:
            return await self._forms.handle(chat_id, form_url, entry)
```

- [ ] **Step 4: Запустить тесты, убедиться что проходят**

Run: `cd ~/projects/work-autopilot && uv run pytest -q`
Expected: PASS

- [ ] **Step 5: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/tasks/chat_rules.py src/autopilot/tasks/chat.py tests/test_chat_form_detect.py
git commit -m "feat(chat): ловим ссылку на анкету на любом хосте, а не только Google"
```

---

### Task 7: Фото и уведомления о форме

**Files:**
- Modify: `src/autopilot/notify.py`
- Modify: `src/autopilot/tasks/notifier.py`
- Test: `tests/test_form_notifications.py`

**Interfaces:**
- Consumes: `OutcomeNotifier._emit` (дедуп по `(чат, событие)`), `notifications_enabled`.
- Produces:
  - `TelegramNotifier.send_photo(path: Path, caption: str) -> int | None`
  - `OutcomeNotifier.notify_form_submitted(entry, form_url: str, filled: int) -> None` (событие `form_ok`)
  - `OutcomeNotifier.notify_form_stuck(entry, form_url: str, reason: str, shot: str) -> None` (событие `form_stuck`)

- [ ] **Step 1: Написать падающий тест**

```python
import asyncio
from dataclasses import dataclass

from autopilot.store import Store
from autopilot.tasks.notifier import OutcomeNotifier


@dataclass
class Entry:
    id: str = "777"
    title: str = "Fullstack-разработчик"
    employer: str = "Маяк"
    status: str = ""
    when_text: str = "15:18"
    rejected: bool = False


class FakeTransport:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.sent = []
        self.photos = []

    async def send(self, text):
        self.sent.append(text)
        return len(self.sent)

    async def send_photo(self, path, caption):
        self.photos.append((str(path), caption))
        return len(self.photos)


def _notifier(tmp_path, tr):
    store = Store(tmp_path / "db.sqlite")
    return OutcomeNotifier(tr, store, "fullstack", tmp_path), store


def test_submitted_ping_mentions_employer_and_form(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_submitted(Entry(), "https://x.test/f", 5))
    finally:
        store.close()
    assert len(tr.sent) == 1
    body = tr.sent[0]
    assert "Маяк" in body and "https://x.test/f" in body and "5" in body
    assert "[fullstack]" in body
    assert "https://hh.ru/chat/777" in body


def test_submitted_ping_dedups(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_submitted(Entry(), "https://x.test/f", 5))
        asyncio.run(n.notify_form_submitted(Entry(), "https://x.test/f", 5))
    finally:
        store.close()
    assert len(tr.sent) == 1


def test_stuck_sends_photo_with_reason(tmp_path):
    shot = tmp_path / "s.png"
    shot.write_bytes(b"png")
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_stuck(Entry(), "https://x.test/f", "на странице капча",
                                        str(shot)))
    finally:
        store.close()
    assert len(tr.photos) == 1
    path, caption = tr.photos[0]
    assert path == str(shot)
    assert "капча" in caption and "https://x.test/f" in caption


def test_stuck_without_shot_falls_back_to_text(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_stuck(Entry(), "https://x.test/f", "лимит шагов", ""))
    finally:
        store.close()
    assert tr.photos == []
    assert len(tr.sent) == 1
    assert "лимит шагов" in tr.sent[0]


def test_disabled_transport_sends_nothing(tmp_path):
    tr = FakeTransport(enabled=False)
    n, store = _notifier(tmp_path, tr)
    try:
        asyncio.run(n.notify_form_submitted(Entry(), "https://x.test/f", 1))
        asyncio.run(n.notify_form_stuck(Entry(), "https://x.test/f", "капча", ""))
    finally:
        store.close()
    assert tr.sent == [] and tr.photos == []
```

- [ ] **Step 2: Запустить тест, убедиться что падает**

Run: `cd ~/projects/work-autopilot && uv run pytest tests/test_form_notifications.py -v`
Expected: FAIL — `AttributeError: 'OutcomeNotifier' object has no attribute 'notify_form_submitted'`

- [ ] **Step 3: Реализовать транспорт фото**

В `notify.py`, метод класса `TelegramNotifier` после `send`:

```python
    async def send_photo(self, path, caption: str) -> int | None:
        """Отправить картинку с подписью. Возвращает message_id при успехе. Не бросает."""
        if not self.enabled:
            return None
        url = f"https://api.telegram.org/bot{self._token}/sendPhoto"
        try:
            with open(path, "rb") as fh:
                files = {"photo": (Path(path).name, fh, "image/png")}
                data = {"chat_id": self._chat_id, "caption": caption[:1000]}
                async with httpx.AsyncClient(timeout=_TIMEOUT_S * 3) as client:
                    resp = await client.post(url, data=data, files=files)
            if resp.status_code == 200:
                body = resp.json()
                if body.get("ok"):
                    return int(body["result"]["message_id"])
                logger.warning("Telegram sendPhoto ok=false: {}", resp.text[:200])
                return None
            logger.warning("Telegram sendPhoto {}: {}", resp.status_code, resp.text[:200])
            return None
        except Exception:  # noqa: BLE001 — уведомление не должно ронять проход
            logger.exception("Не удалось отправить скриншот в Telegram")
            return None
```

- [ ] **Step 4: Реализовать уведомления о форме**

В `notifier.py` добавить методы `OutcomeNotifier`:

```python
    async def notify_form_submitted(self, entry, form_url: str, filled: int) -> None:
        """Форма реально отправлена — короткий пинг пользователю."""
        if not self._tx.enabled or not notifications_enabled(self._data_dir):
            return
        body = self._form_body("✅ Анкета отправлена", entry, form_url,
                               f"Заполнено полей: {filled}")
        await self._emit_text("form_ok", entry, body)

    async def notify_form_stuck(self, entry, form_url: str, reason: str, shot: str) -> None:
        """Агент упёрся в тупик — скриншот и причина, доделывать вручную."""
        if not self._tx.enabled or not notifications_enabled(self._data_dir):
            return
        body = self._form_body("⚠️ Анкету нужно доделать вручную", entry, form_url, reason)
        key = f"notify:form_stuck:{entry.id}"
        try:
            if self._store.message_seen(key):
                return
            if shot and Path(shot).exists():
                message_id = await self._tx.send_photo(shot, body)
            else:
                message_id = await self._tx.send(body)
            if message_id:
                self._store.mark_message(key)
                self._store.record_notify_target(message_id, self._profile, entry.id)
                logger.info("🔔 Уведомление (form_stuck) отправлено: {}",
                            entry.employer or entry.id)
        except Exception:  # noqa: BLE001 — уведомление не должно ронять проход по чату
            logger.exception("Ошибка отправки уведомления {}", key)

    async def _emit_text(self, event: str, entry, body: str) -> None:
        key = f"notify:{event}:{entry.id}"
        try:
            if self._store.message_seen(key):
                return
            message_id = await self._tx.send(body)
            if message_id:
                self._store.mark_message(key)
                self._store.record_notify_target(message_id, self._profile, entry.id)
                logger.info("🔔 Уведомление ({}) отправлено: {}", event,
                            entry.employer or entry.id)
        except Exception:  # noqa: BLE001 — уведомление не должно ронять проход по чату
            logger.exception("Ошибка отправки уведомления {}", key)

    def _form_body(self, title: str, entry, form_url: str, tail: str) -> str:
        lines = [
            f"🔔 [{self._profile}] {title}",
            f"Работодатель: {entry.employer or '—'}",
            f"Вакансия: {entry.title or '—'}",
            f"Форма: {form_url}",
        ]
        if tail:
            lines.append(tail)
        lines.append(f"→ {_CHAT_URL.format(id=entry.id)}")
        return "\n".join(lines)
```

Импорт `from pathlib import Path` в `notifier.py` уже есть — проверить и не дублировать.

- [ ] **Step 5: Прокинуть нотификатор и каталог скриншотов до `FormHandler`**

`ChatResponder` уже получает `notifier=notifier` (`orchestrator.py:80`), но до `FormHandler`
его не доносит. В `src/autopilot/tasks/chat.py:81` заменить конструирование на:

```python
        self._forms = FormHandler(
            adapter, brain, store, prompts, form_submit, cv_path, form_facts, profile,
            notifier=notifier, shot_dir=shot_dir,
        )
```

В сигнатуру `ChatResponder.__init__` (`chat.py:60-70`) добавить `shot_dir=None` после
`profile`. В `orchestrator.py` в вызове `ChatResponder(...)` (строки 76-81) добавить
`shot_dir=data_dir / "forms"` — переменная `data_dir` там уже есть (`orchestrator.py:44`).

- [ ] **Step 6: Запустить тесты, убедиться что проходят**

Run: `cd ~/projects/work-autopilot && uv run pytest -q`
Expected: PASS

- [ ] **Step 7: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/notify.py src/autopilot/tasks/notifier.py src/autopilot/tasks/chat.py \
        tests/test_form_notifications.py
git commit -m "feat(notify): TG-уведомления об отправленной и застрявшей анкете"
```

---

### Task 8: CLI `fill-form` для живой проверки

**Files:**
- Modify: `src/autopilot/__main__.py`
- Modify: `src/autopilot/orchestrator.py`
- Test: ручная проверка (юнит-тестов нет — команда поднимает браузер)

**Interfaces:**
- Consumes: `fill_web_form` (Task 4), `BrowserSession`, `QwenBrain`, `load_site_bundle`.
- Produces: `async def run_fill_form(settings, bundle, url: str, submit: bool) -> None` в `orchestrator.py`; команда `autopilot fill-form <url> [--no-submit]`.

- [ ] **Step 1: Добавить функцию в `orchestrator.py`**

```python
async def run_fill_form(settings: Settings, bundle: SiteBundle, url: str, submit: bool) -> None:
    """Разовый прогон агента по форме — для отладки на живых сайтах без ожидания письма."""
    from .site.webform import fill_web_form

    brain = QwenBrain(settings)
    facts = bundle.form_facts or ""

    def answer(question: str, options: list[str], kind: str) -> str:
        if kind == "choice" and options:
            return brain.complete(
                system=bundle.prompts.chat_system,
                user=(f"Поле-выбор в анкете: «{question}».\n"
                      f"Варианты: {' | '.join(options)}\n"
                      f"Данные кандидата: {facts}\n"
                      "Верни РОВНО текст одного подходящего варианта, без пояснений."),
            )
        return brain.complete(
            system=bundle.prompts.chat_system,
            user=(f"Заполни ОДНО поле анкеты. Вопрос: «{question}».\n"
                  f"Данные кандидата: {facts}\n"
                  "Верни ТОЛЬКО значение поля, без пояснений."),
        )

    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        res = await fill_web_form(
            session.context, url, answer, submit, settings.cv_path, brain=brain,
            shot_dir=settings.db_path.parent / "forms", tag="cli",
        )
    logger.info("Результат: {}", res)
```

- [ ] **Step 2: Добавить команду в `__main__.py`**

В список позиционных команд парсера добавить `fill-form`, плюс аргументы:

```python
    parser.add_argument("--url", default="", help="ссылка на форму для команды fill-form")
    parser.add_argument(
        "--no-submit", action="store_true",
        help="fill-form: заполнить, но не нажимать отправку",
    )
```

И ветку после `reply-hr`:

```python
    if args.command == "fill-form":
        if not args.url:
            print("нужен --url со ссылкой на форму", file=sys.stderr)
            raise SystemExit(2)
        from .orchestrator import run_fill_form
        asyncio.run(run_fill_form(settings, bundle, args.url, submit=not args.no_submit))
        return
```

- [ ] **Step 3: Проверить, что весь набор тестов зелёный**

Run: `cd ~/projects/work-autopilot && uv run pytest -q`
Expected: PASS

- [ ] **Step 4: Живая проверка на форме Маяка, БЕЗ отправки**

Run:
```bash
cd ~/projects/work-autopilot
uv run autopilot fill-form --url https://global-generations.com/careers/jobs/fullstack --no-submit
```

Ожидаемо: браузер открывается, в логе видно снимок элементов и решения агента,
итоговый статус — `filled` либо `stuck` с внятным `reason`. Форма не отправляется.
Показать вывод пользователю до включения пути в проход по чатам.

- [ ] **Step 5: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/__main__.py src/autopilot/orchestrator.py
git commit -m "feat(cli): fill-form для прогона агента по форме вручную"
```

---

## Порядок и зависимости

```
Task 1 (снимок) ─┐
Task 2 (действия)┼→ Task 3 (цикл) → Task 4 (точка входа) → Task 5 (исходы) → Task 8 (CLI)
                 │                                              ↑
Task 6 (детект ссылки) ────────────────────────────────────────┤
Task 7 (уведомления) ──────────────────────────────────────────┘
```

Tasks 1 и 2 независимы и делаются параллельно. Task 6 и 7 независимы от 1–4, но их приёмка
завязана на Task 5 (там сходятся исходы), поэтому 5 должен идти раньше 8.

## Проверка результата целиком

После Task 8 и живой проверки:

1. `uv run pytest -q` — весь набор зелёный.
2. `uv run autopilot fill-form --url <живая форма> --no-submit` — агент доходит до кнопки
   отправки и останавливается.
3. Проход по чатам в dry-run: `uv run autopilot once --dry` (если флаг поддерживается
   профилем) — в логе видно `📝 Чат … нашёл форму … заполняю`, статус `filled`, в TG тихо.
4. Боевой прогон включается только после пункта 3.
