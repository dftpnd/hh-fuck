# Детект недоступной для отклика вакансии (forceQuickResponse) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Распознавать по URL экран hh «недоступна эта вакансия» (редирект формы отклика на `…?forceQuickResponse=true`), аккуратно выходить из вакансии без reload/спама, помечать её глобально `unavailable` и продолжать проход.

**Architecture:** Три точки: (1) новое исключение `ResponseUnavailable` + детектор по URL в `respond_to_listing` до проверок формы; (2) `apply_from_queue` ловит его, зовёт `store.mark_unavailable(vid)` и идёт дальше без `break`; (3) `store.candidates_for` фильтрует `unavailable = 0`, чтобы помеченная вакансия ушла из пула для всех профилей. Семантика совпадает с веткой enrich-403 (`VacancyUnavailable` → `mark_unavailable`).

**Tech Stack:** Python 3, Playwright (async), pytest, SQLite (`autopilot.store.Store`).

## Global Constraints

- Никаких комментариев в исходниках (кроме функционально обязательных). Код объясняет себя именами.
- Строки логов/UI — на русском (в тон проекту).
- Репозиторий work-autopilot, ветка `main`. Git-ветки не создавать.
- Помечаем недоступность глобально через `queue.unavailable`, а не запись в `applications`.
- Проход откликов НЕ прерывать на недоступной вакансии (бот авторизован — это отдельная вакансия).
- Детекция строго по URL: `"forceQuickResponse" in self._page.url`.

---

### Task 1: Исключение `ResponseUnavailable` + детектор в `respond_to_listing`

**Files:**
- Modify: `src/autopilot/site/base.py` — новый класс-исключение после `CaptchaUnsolved` (после строки 39).
- Modify: `src/autopilot/site/hh_listings.py` — импорт из `.base` (строки 15-23); детектор-предикат (рядом с `_daily_limit_reached`, после строки 289); проверка в `respond_to_listing` между капча-веткой и daily-limit (после строки 181, перед строкой 183).
- Test: `tests/test_apply_unavailable.py` (создать).

**Interfaces:**
- Produces:
  - `class ResponseUnavailable(Exception)` в `autopilot.site.base`.
  - `HhListingsOps._response_unavailable(self) -> bool` — `True`, если текущий URL страницы содержит `forceQuickResponse`.
  - `HhListingsOps.respond_to_listing` кидает `ResponseUnavailable(listing.title)` при таком URL, ДО попытки заполнить письмо.

- [ ] **Step 1: Написать падающий тест**

Создать `tests/test_apply_unavailable.py`:

```python
import asyncio

import pytest

from autopilot.site.base import Listing, ResponseUnavailable
from autopilot.site.hh_listings import HhListingsOps

FORCE_QUICK_URL = "https://hh.ru/vacancy/1?forceQuickResponse=true"


class _FakePage:
    def __init__(self, url):
        self._url = url
        self.gotos = []

    @property
    def url(self):
        return self._url

    async def goto(self, url, **kwargs):
        self.gotos.append(url)

    async def wait_for_timeout(self, ms):
        return None


def _listing():
    return Listing(id="1", title="LLM разработчик", body="", url="https://hh.ru/vacancy/1")


def test_respond_raises_on_force_quick_response():
    page = _FakePage(FORCE_QUICK_URL)
    ops = HhListingsOps(page, None)
    with pytest.raises(ResponseUnavailable):
        asyncio.run(ops.respond_to_listing(_listing(), "письмо", lambda q, o: ""))
    assert page.gotos == [
        "https://hh.ru/applicant/vacancy_response?vacancyId=1"
    ], "должны только открыть форму, без reload"
```

- [ ] **Step 2: Прогнать тест — убедиться, что падает**

Run: `cd ~/projects/work-autopilot && python -m pytest tests/test_apply_unavailable.py -v`
Expected: FAIL — `ImportError: cannot import name 'ResponseUnavailable'`.

- [ ] **Step 3: Добавить исключение в `base.py`**

В `src/autopilot/site/base.py` после класса `CaptchaUnsolved` (после строки 39) вставить:

```python
class ResponseUnavailable(Exception):
    """hh увёл форму отклика на forceQuickResponse — вакансия недоступна для отклика
    (снята/ограничена работодателем), хотя сессия авторизована. Не проблема прохода:
    помечаем вакансию unavailable (недоступна всем) и продолжаем со следующей."""
```

- [ ] **Step 4: Импортировать в `hh_listings.py`**

В `src/autopilot/site/hh_listings.py` в блок импорта из `.base` (строки 15-23) добавить `ResponseUnavailable` в алфавитном порядке (после `ResponseNeedsQuestions`):

```python
from .base import (
    AlreadyApplied,
    CaptchaUnsolved,
    DailyLimitReached,
    LikelyRejection,
    Listing,
    NoCoverLetterField,
    ResponseNeedsQuestions,
    ResponseUnavailable,
)
```

- [ ] **Step 5: Добавить предикат-детектор**

В `src/autopilot/site/hh_listings.py` после метода `_daily_limit_reached` (после строки 289) вставить:

```python
    def _response_unavailable(self) -> bool:
        return "forceQuickResponse" in self._page.url
```

- [ ] **Step 6: Вставить проверку в `respond_to_listing`**

В `src/autopilot/site/hh_listings.py` между концом капча-ветки (после строки 181, `await self._page.wait_for_timeout(600)`) и комментарием про суточный лимит (перед строкой 183) вставить:

```python
        if self._response_unavailable():
            logger.info(
                "hh: '{}' — forceQuickResponse (недоступна для отклика)", listing.title
            )
            raise ResponseUnavailable(listing.title)

```

- [ ] **Step 7: Прогнать тест — убедиться, что проходит**

Run: `cd ~/projects/work-autopilot && python -m pytest tests/test_apply_unavailable.py -v`
Expected: PASS.

- [ ] **Step 8: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/site/base.py src/autopilot/site/hh_listings.py tests/test_apply_unavailable.py
git commit -m "feat(apply): детект недоступной вакансии по forceQuickResponse

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 2: `candidates_for` исключает `unavailable = 1`

**Files:**
- Modify: `src/autopilot/store.py` — SQL в `candidates_for` (последняя строка литерала запроса, строка ~424).
- Test: `tests/test_candidates_unavailable.py` (создать).

**Interfaces:**
- Consumes: `Store.enqueue`, `Store.mark_unavailable`, `Store.candidates_for` (существующие).
- Produces: `candidates_for(profile)` больше не возвращает строки вакансий с `unavailable = 1`.

- [ ] **Step 1: Написать падающий тест**

Создать `tests/test_candidates_unavailable.py`:

```python
from autopilot.store import Store


def test_candidates_for_excludes_unavailable(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("Rust", "1", "Доступная", "u1", "rust")
    store.enqueue("Rust", "2", "Снятая", "u2", "rust")
    store.mark_unavailable("2")
    rows = store.candidates_for("p")
    assert [r[0] for r in rows] == ["1"]
```

- [ ] **Step 2: Прогнать тест — убедиться, что падает**

Run: `cd ~/projects/work-autopilot && python -m pytest tests/test_candidates_unavailable.py -v`
Expected: FAIL — `assert ['1', '2'] == ['1']` (сейчас `candidates_for` игнорирует `unavailable`).

- [ ] **Step 3: Добавить фильтр в SQL**

В `src/autopilot/store.py`, в методе `candidates_for`, изменить последнюю строку литерала `sql` (закрывающую `NOT EXISTS`) — было:

```python
            ")"
        )
```

стало:

```python
            ") AND q.unavailable = 0"
        )
```

- [ ] **Step 4: Прогнать тест — убедиться, что проходит**

Run: `cd ~/projects/work-autopilot && python -m pytest tests/test_candidates_unavailable.py -v`
Expected: PASS.

- [ ] **Step 5: Прогнать соседние тесты пула — не сломали ли выборку**

Run: `cd ~/projects/work-autopilot && python -m pytest tests/test_candidates_groups.py tests/test_company_daily_dedup.py tests/test_unenriched_no_apply.py -v`
Expected: PASS (все).

- [ ] **Step 6: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/store.py tests/test_candidates_unavailable.py
git commit -m "fix(store): candidates_for исключает unavailable-вакансии из пула

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

### Task 3: `apply_from_queue` помечает недоступную и продолжает проход

**Files:**
- Modify: `src/autopilot/tasks/listings.py` — импорт `ResponseUnavailable` (блок импортов из `..site.base`); новый `except` в `apply_from_queue` после ветки `LikelyRejection` (после строки 284).
- Test: `tests/test_apply_marks_unavailable.py` (создать).

**Interfaces:**
- Consumes: `ResponseUnavailable` (Task 1), `Store.mark_unavailable`, `Store.candidates_for` с фильтром unavailable (Task 2).
- Produces: `ListingHunter.apply_from_queue` при `ResponseUnavailable` из `_handle_one` вызывает `self._store.mark_unavailable(vid)`, логирует и продолжает цикл (без `break`).

- [ ] **Step 1: Написать падающий тест**

Создать `tests/test_apply_marks_unavailable.py`:

```python
import asyncio
from types import SimpleNamespace

import numpy as np

from autopilot import embed
from autopilot.site.base import ResponseUnavailable
from autopilot.store import Store
from autopilot.tasks.listings import ListingHunter


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def _hunter(store):
    flt = SimpleNamespace(daily_limit=200, max_per_run=42)
    return ListingHunter(
        adapter=None, brain=None, store=store, guard=None, prompts=None,
        flt=flt, reviewer=None, answerer=None, embedder=_StubEmbedder(),
        profile="p", profile_text="резюме",
    )


def test_apply_marks_unavailable_and_continues(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("Rust", "1", "Первая", "u1", "rust", _vec())
    store.enqueue("Rust", "2", "Вторая", "u2", "rust", _vec())
    store.enrich_row("1", "полное описание один", "2026-07-01", _vec())
    store.enrich_row("2", "полное описание два", "2026-07-02", _vec())

    hunter = _hunter(store)
    seen = []

    async def fake_handle_one(listing):
        seen.append(listing.id)
        raise ResponseUnavailable(listing.title)

    hunter._handle_one = fake_handle_one
    handled = asyncio.run(hunter.apply_from_queue())

    assert handled == 2, "проход не должен прерываться на недоступной"
    assert set(seen) == {"1", "2"}
    assert store.candidates_for("p") == [], "обе помечены unavailable и ушли из пула"
```

- [ ] **Step 2: Прогнать тест — убедиться, что падает**

Run: `cd ~/projects/work-autopilot && python -m pytest tests/test_apply_marks_unavailable.py -v`
Expected: FAIL — `ResponseUnavailable` не ловится (падает в общий `except Exception` → `record_application(... "failed" ...)`, вакансии остаются в пуле, `candidates_for` не пуст / либо ошибка импорта).

- [ ] **Step 3: Импортировать `ResponseUnavailable` в `listings.py`**

В `src/autopilot/tasks/listings.py` найти блок импорта исключений адаптера из `..site.base` и добавить `ResponseUnavailable` в него (сохранив алфавитный/существующий порядок рядом с `LikelyRejection`, `NoCoverLetterField`, `ResponseNeedsQuestions`).

- [ ] **Step 4: Добавить `except`-ветку**

В `src/autopilot/tasks/listings.py`, в `apply_from_queue`, после блока `except LikelyRejection:` (после строки 284, перед `except NoCoverLetterField:`) вставить:

```python
            except ResponseUnavailable:
                self._store.mark_unavailable(vid)
                logger.info(
                    "🚫 hh: «{}» недоступна для отклика — помечаю снятой", title
                )
```

- [ ] **Step 5: Прогнать тест — убедиться, что проходит**

Run: `cd ~/projects/work-autopilot && python -m pytest tests/test_apply_marks_unavailable.py -v`
Expected: PASS.

- [ ] **Step 6: Прогнать весь набор тестов откликов/пула**

Run: `cd ~/projects/work-autopilot && python -m pytest tests/test_apply_unavailable.py tests/test_apply_marks_unavailable.py tests/test_candidates_unavailable.py tests/test_apply_captcha.py tests/test_unenriched_no_apply.py -v`
Expected: PASS (все).

- [ ] **Step 7: Коммит**

```bash
cd ~/projects/work-autopilot
git add src/autopilot/tasks/listings.py tests/test_apply_marks_unavailable.py
git commit -m "feat(apply): недоступную вакансию помечаем снятой и идём дальше

Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"
```

---

## Итоговая проверка

- [ ] Прогнать весь тест-сьют репозитория:

Run: `cd ~/projects/work-autopilot && python -m pytest -q`
Expected: всё зелёное.
