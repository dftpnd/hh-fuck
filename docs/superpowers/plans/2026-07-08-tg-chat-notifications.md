# TG-уведомления о позитивных исходах чата — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Автопилот шлёт Telegram-пинг, когда в чате появился позитивный исход (собеседование / оставлены контакты / прочий позитив), плюс кнопка-тумблер вкл/выкл на виджете здоровья.

**Architecture:** Уведомление — чистый side-effect в `ChatResponder._handle_chat` (маршрутизация не меняется). Транспорт (`TelegramNotifier`) отделён от политики (`OutcomeNotifier`: дедуп + формат + тумблер) и от классификатора позитива (`PositiveClassifier`, по образцу `RejectionClassifier`). Глобальный тумблер — файл `data/notify.json`, который читает автопилот и пишет виджет (отдельный Rust-репо). Связь между репозиториями — только через этот файл.

**Tech Stack:** Python 3.12 (asyncio, httpx, pydantic-settings, sqlite через `Store`), DeepSeek LLM через `QwenBrain`; виджет — Rust/egui (serde_json). Тесты — pytest (Python) и `cargo test` (Rust).

## Global Constraints

- Уведомление НЕ меняет возвращаемый `ChatState` в `_handle_chat` — только side-effect.
- Сбой сети/LLM/уведомления НЕ роняет проход по чатам (всё в try/except, fail-safe).
- Один бот, токен в `.env` (`TELEGRAM_BOT_TOKEN`, gitignored). `chat_id` — свой у каждого профиля в config (`telegram_chat_id`).
- Пустой токен ИЛИ пустой `chat_id` → уведомления выключены (no-op), ничего не ломается.
- Тумблер `data/notify.json`: нет файла или битый JSON → **включено** (fail-open).
- Дедуп: одно уведомление на `(чат, событие)` через `handled_messages`, ключ `notify:<event>:<chat_id>`; помечаем только после успешной отправки.
- Deep-link на чат: `https://hh.ru/chat/<chat_id>` (константа в одном месте).
- Комментарии/строки — на русском, как в остальном коде.

---

### Task 1: Чистые предикаты `has_contacts` и `positive_keyword_hit` + тест-инфраструктура

**Files:**
- Modify: `src/autopilot/tasks/chat_rules.py` (добавить два предиката + списки-маркеры)
- Modify: `pyproject.toml` (dev-группа с pytest + конфиг pytest)
- Create: `tests/test_chat_rules_notify.py`

**Interfaces:**
- Produces: `chat_rules.has_contacts(text: str) -> bool`, `chat_rules.positive_keyword_hit(text: str) -> bool`

- [ ] **Step 1: Настроить pytest**

В `pyproject.toml` в конец файла добавить:

```toml
[dependency-groups]
dev = ["pytest>=8"]

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
```

- [ ] **Step 2: Написать падающий тест**

Создать `tests/test_chat_rules_notify.py`:

```python
from autopilot.tasks import chat_rules


def test_has_contacts_detects_phone():
    assert chat_rules.has_contacts("Звоните +7 917 899-23-03")
    assert chat_rules.has_contacts("мой тел 89178992303")


def test_has_contacts_detects_telegram_and_email():
    assert chat_rules.has_contacts("пишите в тг @recruiter_ivan")
    assert chat_rules.has_contacts("почта hr@company.ru жду резюме")
    assert chat_rules.has_contacts("https://t.me/hr_company")


def test_has_contacts_false_on_plain_text():
    assert not chat_rules.has_contacts("Расскажите про ваш опыт с React?")
    assert not chat_rules.has_contacts("")


def test_positive_keyword_hit():
    assert chat_rules.positive_keyword_hit("Хотим пригласить вас на собеседование")
    assert chat_rules.positive_keyword_hit("Готовы предложить оффер")
    assert not chat_rules.positive_keyword_hit("Пришлите тестовое задание до пятницы")
```

- [ ] **Step 3: Запустить тест — убедиться, что падает**

Run: `uv run --group dev pytest tests/test_chat_rules_notify.py -v`
Expected: FAIL — `AttributeError: module 'autopilot.tasks.chat_rules' has no attribute 'has_contacts'`

- [ ] **Step 4: Реализовать предикаты**

В `src/autopilot/tasks/chat_rules.py` после блока `_REJECT_STATUS_MARKERS` добавить:

```python
# --- Позитивные исходы (для TG-уведомлений) ---

# Телефон: 10–11 цифр с опциональными +, пробелами, скобками, дефисами.
_PHONE_RE = re.compile(r"(?:\+?\d[\s\-()]?){10,}")
# Телеграм-ник @name (5+ символов) — но не e-mail (перед @ не должно быть слова).
_TG_RE = re.compile(r"(?<![\w.])@[A-Za-z][A-Za-z0-9_]{4,}")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# Ссылки на мессенджеры/созвоны.
_CONTACT_URL_RE = re.compile(
    r"https?://(?:t\.me/|wa\.me/|api\.whatsapp\.com/|meet\.google\.com/|"
    r"zoom\.us/|telemost\.yandex\.)", re.IGNORECASE
)

# Маркеры позитивного исхода — дешёвый гейт перед LLM (как _REJECT_MARKERS).
_POSITIVE_MARKERS = (
    "пригласить", "приглашаем", "приглашение", "оффер", "предложить работу",
    "готовы предложить", "хотим предложить", "созвон", "созвониться", "свяжемся",
    "свяжется", "выйти на связь", "пройти собеседование", "назначить собеседование",
    "понравил", "заинтересовал", "берём", "выходите", "оформ",
)


def has_contacts(text: str) -> bool:
    """В сообщении работодателя оставлены контакты для связи (телефон/тг/почта/ссылка)."""
    t = text or ""
    return bool(
        _EMAIL_RE.search(t)
        or _TG_RE.search(t)
        or _CONTACT_URL_RE.search(t)
        or _PHONE_RE.search(t)
    )


def positive_keyword_hit(text: str) -> bool:
    """Дешёвый keyword-гейт позитива (без совпадений LLM не зовём)."""
    low = (text or "").lower()
    return any(mk in low for mk in _POSITIVE_MARKERS)
```

- [ ] **Step 5: Запустить тест — убедиться, что проходит**

Run: `uv run --group dev pytest tests/test_chat_rules_notify.py -v`
Expected: PASS (4 passed)

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml tests/test_chat_rules_notify.py src/autopilot/tasks/chat_rules.py
git commit -m "feat(chat): предикаты has_contacts/positive_keyword_hit + pytest"
```

---

### Task 2: `PositiveClassifier` (keyword-гейт + LLM)

**Files:**
- Create: `src/autopilot/tasks/positive.py`
- Create: `tests/test_positive_classifier.py`

**Interfaces:**
- Consumes: `chat_rules.positive_keyword_hit`, `QwenBrain.complete_json(system: str, user: str) -> dict`
- Produces: `PositiveClassifier(brain).is_positive(text: str) -> bool`

- [ ] **Step 1: Написать падающий тест**

Создать `tests/test_positive_classifier.py`:

```python
from autopilot.tasks.positive import PositiveClassifier


class FakeBrain:
    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = 0

    def complete_json(self, system, user):
        self.calls += 1
        return self.verdict


def test_no_keyword_skips_llm():
    brain = FakeBrain({"positive": True})
    assert PositiveClassifier(brain).is_positive("Пришлите тестовое задание") is False
    assert brain.calls == 0  # LLM не звали


def test_keyword_and_llm_confirms():
    brain = FakeBrain({"positive": True})
    assert PositiveClassifier(brain).is_positive("Хотим пригласить вас") is True
    assert brain.calls == 1


def test_keyword_but_llm_rejects():
    brain = FakeBrain({"positive": False})
    assert PositiveClassifier(brain).is_positive("Готовы предложить тест") is False


def test_llm_error_returns_false():
    class Boom:
        def complete_json(self, system, user):
            raise RuntimeError("llm down")

    assert PositiveClassifier(Boom()).is_positive("Приглашаем на собеседование") is False
```

- [ ] **Step 2: Запустить — убедиться, что падает**

Run: `uv run --group dev pytest tests/test_positive_classifier.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'autopilot.tasks.positive'`

- [ ] **Step 3: Реализовать классификатор**

Создать `src/autopilot/tasks/positive.py`:

```python
"""Классификатор ПОЗИТИВНОГО исхода отклика (SRP, зеркало RejectionClassifier).
Двухступенчато: дешёвый keyword-гейт → подтверждение LLM. Используется только для
TG-уведомлений; при любом сбое считаем «не позитив» (лучше пропустить, чем ложный пинг).
"""
from __future__ import annotations

from loguru import logger

from ..llm import QwenBrain
from . import chat_rules


class PositiveClassifier:
    def __init__(self, brain: QwenBrain) -> None:
        self._brain = brain

    def is_positive(self, text: str) -> bool:
        """Позитивный ли исход (приглашение/интерес/оффер). Без keyword — LLM не зовём."""
        if not chat_rules.positive_keyword_hit(text):
            return False
        try:
            verdict = self._brain.complete_json(
                system=(
                    "Ты классифицируешь сообщение работодателя в чате по отклику на "
                    "вакансию. Отвечай строго JSON без пояснений."
                ),
                user=(
                    f"Сообщение работодателя: «{text}»\n\n"
                    "Это ПОЗИТИВНЫЙ исход для соискателя — приглашение на собеседование, "
                    "интерес к кандидату, оффер или просьба связаться/созвониться "
                    "(а НЕ рутинный вопрос анкеты и НЕ отказ)? "
                    'Ответь: {"positive": true} или {"positive": false}.'
                ),
            )
        except Exception:  # noqa: BLE001 — сбой LLM не должен слать ложный пинг
            logger.exception("LLM-классификация позитива не удалась — считаю не позитивом")
            return False
        return bool(verdict.get("positive"))
```

- [ ] **Step 4: Запустить — убедиться, что проходит**

Run: `uv run --group dev pytest tests/test_positive_classifier.py -v`
Expected: PASS (4 passed)

- [ ] **Step 5: Commit**

```bash
git add src/autopilot/tasks/positive.py tests/test_positive_classifier.py
git commit -m "feat(chat): PositiveClassifier (keyword-гейт + LLM)"
```

---

### Task 3: `TelegramNotifier` + функции флага тумблера

**Files:**
- Create: `src/autopilot/notify.py`
- Create: `tests/test_notify.py`
- Modify: `pyproject.toml` (добавить `httpx` в dependencies)

**Interfaces:**
- Produces:
  - `TelegramNotifier(token: str, chat_id: str)` с `.enabled: bool` и `async send(text: str) -> bool`
  - `notifications_enabled(data_dir: Path) -> bool`
  - `set_notifications_enabled(data_dir: Path, value: bool) -> None`

- [ ] **Step 1: Добавить httpx в зависимости**

В `pyproject.toml` в список `dependencies` добавить строку:

```toml
    "httpx>=0.27",
```

Затем: `uv sync`

- [ ] **Step 2: Написать падающий тест**

Создать `tests/test_notify.py`:

```python
import asyncio

from autopilot.notify import (
    TelegramNotifier,
    notifications_enabled,
    set_notifications_enabled,
)


def test_disabled_when_no_token_or_chat_id():
    assert TelegramNotifier("", "123").enabled is False
    assert TelegramNotifier("tok", "").enabled is False
    assert TelegramNotifier("tok", "123").enabled is True


def test_send_noop_when_disabled():
    n = TelegramNotifier("", "")
    assert asyncio.run(n.send("привет")) is False  # не должно пытаться слать в сеть


def test_toggle_flag_roundtrip(tmp_path):
    assert notifications_enabled(tmp_path) is True  # нет файла → включено
    set_notifications_enabled(tmp_path, False)
    assert notifications_enabled(tmp_path) is False
    set_notifications_enabled(tmp_path, True)
    assert notifications_enabled(tmp_path) is True


def test_enabled_on_broken_json(tmp_path):
    (tmp_path / "notify.json").write_text("{not json", encoding="utf-8")
    assert notifications_enabled(tmp_path) is True  # fail-open
```

- [ ] **Step 3: Запустить — убедиться, что падает**

Run: `uv run --group dev pytest tests/test_notify.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'autopilot.notify'`

- [ ] **Step 4: Реализовать модуль**

Создать `src/autopilot/notify.py`:

```python
"""Telegram-транспорт для уведомлений о позитивных исходах чата + флаг тумблера.

Транспорт ничего не знает про hh/чаты — только шлёт текст. Флаг вкл/выкл живёт в
`data/notify.json` (пишет виджет здоровья, читает автопилот); нет файла → включено.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
from loguru import logger

_TIMEOUT_S = 10.0


class TelegramNotifier:
    def __init__(self, token: str, chat_id: str) -> None:
        self._token = (token or "").strip()
        self._chat_id = str(chat_id or "").strip()

    @property
    def enabled(self) -> bool:
        """Есть и токен, и адресат — иначе уведомления просто выключены."""
        return bool(self._token and self._chat_id)

    async def send(self, text: str) -> bool:
        """Отправить сообщение боту. Возвращает True при успехе. Никогда не бросает."""
        if not self.enabled:
            return False
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "disable_web_page_preview": False,
        }
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:
                resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                return True
            logger.warning("Telegram sendMessage {}: {}", resp.status_code, resp.text[:200])
            return False
        except Exception:  # noqa: BLE001 — уведомление не должно ронять проход
            logger.exception("Не удалось отправить Telegram-уведомление")
            return False


def _flag_path(data_dir: Path) -> Path:
    return Path(data_dir) / "notify.json"


def notifications_enabled(data_dir: Path) -> bool:
    """Включены ли уведомления (общий тумблер). Нет файла/битый JSON → включено."""
    try:
        data = json.loads(_flag_path(data_dir).read_text(encoding="utf-8"))
        return bool(data.get("enabled", True))
    except FileNotFoundError:
        return True
    except Exception:  # noqa: BLE001 — битый файл не должен выключать уведомления
        return True


def set_notifications_enabled(data_dir: Path, value: bool) -> None:
    """Записать состояние тумблера в `data/notify.json`."""
    path = _flag_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"enabled": bool(value)}), encoding="utf-8")
```

- [ ] **Step 5: Запустить — убедиться, что проходит**

Run: `uv run --group dev pytest tests/test_notify.py -v`
Expected: PASS (4 passed)

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock src/autopilot/notify.py tests/test_notify.py
git commit -m "feat: TelegramNotifier + флаг тумблера notify.json"
```

---

### Task 4: `OutcomeNotifier` (политика + дедуп + формат + тумблер)

**Files:**
- Create: `src/autopilot/tasks/notifier.py`
- Create: `tests/test_outcome_notifier.py`

**Interfaces:**
- Consumes: `TelegramNotifier.send`, `Store.message_seen(key)`, `Store.mark_message(key)`, `PositiveClassifier.is_positive`, `chat_rules.has_contacts`, `notifications_enabled(data_dir)`; `ChatEntry(id, title, employer, status, when_text, rejected)`, `ChatMessage(id, author, text, author_name)`
- Produces:
  - `OutcomeNotifier(transport, store, classifier, profile_name: str, data_dir: Path)`
  - `async consider_interview(entry, last) -> None`
  - `async consider_message(entry, last) -> None`

- [ ] **Step 1: Написать падающий тест**

Создать `tests/test_outcome_notifier.py`:

```python
import asyncio
from dataclasses import dataclass

from autopilot.store import Store
from autopilot.tasks.notifier import OutcomeNotifier


@dataclass
class Entry:
    id: str = "555"
    title: str = "Backend-разработчик"
    employer: str = "ООО Ромашка"
    status: str = "собеседование"
    when_text: str = "17:48"
    rejected: bool = False


@dataclass
class Msg:
    id: str = "m1"
    author: str = "employer"
    text: str = "Приглашаем вас на собеседование в четверг"
    author_name: str = "Иван"


class FakeTransport:
    def __init__(self, ok=True):
        self.ok = ok
        self.sent = []

    async def send(self, text):
        self.sent.append(text)
        return self.ok


class YesPositive:
    def is_positive(self, text):
        return True


class NoPositive:
    def is_positive(self, text):
        return False


def _notifier(tmp_path, transport, classifier):
    store = Store(tmp_path / "db.sqlite")
    return OutcomeNotifier(transport, store, classifier, "bulat", tmp_path), store


def test_interview_sends_once_and_dedups(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, NoPositive())
    try:
        asyncio.run(n.consider_interview(Entry(), Msg()))
        asyncio.run(n.consider_interview(Entry(), Msg()))  # повтор — дедуп
    finally:
        store.close()
    assert len(tr.sent) == 1
    assert "[bulat]" in tr.sent[0]
    assert "https://hh.ru/chat/555" in tr.sent[0]


def test_contacts_trigger(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, NoPositive())
    try:
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="тг @hr_ivan_company")))
    finally:
        store.close()
    assert len(tr.sent) == 1
    assert "Оставлены контакты" in tr.sent[0]


def test_positive_trigger_via_llm(tmp_path):
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, YesPositive())
    try:
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="Хотим пригласить вас")))
    finally:
        store.close()
    assert len(tr.sent) == 1
    assert "Позитивный ответ" in tr.sent[0]


def test_disabled_toggle_blocks_send(tmp_path):
    from autopilot.notify import set_notifications_enabled

    set_notifications_enabled(tmp_path, False)
    tr = FakeTransport()
    n, store = _notifier(tmp_path, tr, YesPositive())
    try:
        asyncio.run(n.consider_interview(Entry(), Msg()))
        asyncio.run(n.consider_message(Entry(status=""), Msg(text="Хотим пригласить вас")))
    finally:
        store.close()
    assert tr.sent == []


def test_failed_send_not_deduped(tmp_path):
    tr = FakeTransport(ok=False)  # отправка не удалась
    n, store = _notifier(tmp_path, tr, NoPositive())
    try:
        asyncio.run(n.consider_interview(Entry(), Msg()))
        tr.ok = True  # сеть починилась
        asyncio.run(n.consider_interview(Entry(), Msg()))  # должен повторить
    finally:
        store.close()
    assert len(tr.sent) == 2
```

- [ ] **Step 2: Запустить — убедиться, что падает**

Run: `uv run --group dev pytest tests/test_outcome_notifier.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'autopilot.tasks.notifier'`

- [ ] **Step 3: Реализовать OutcomeNotifier**

Создать `src/autopilot/tasks/notifier.py`:

```python
"""Политика TG-уведомлений о позитивных исходах чата: решает ЧТО и КОГДА слать,
дедупит и форматирует. Транспорт (TelegramNotifier) и классификатор позитива —
снаружи (DI). Уведомление — чистый side-effect: маршрутизацию чата не меняет.
"""
from __future__ import annotations

from pathlib import Path

from loguru import logger

from ..notify import notifications_enabled
from ..store import Store
from . import chat_rules

# Deep-link на конкретный диалог. Если hh не открывает чат по id — сменить здесь
# на "https://hh.ru/chat" (список диалогов).
_CHAT_URL = "https://hh.ru/chat/{id}"
_QUOTE_MAX = 200


class OutcomeNotifier:
    def __init__(self, transport, store: Store, classifier, profile_name: str,
                 data_dir: Path) -> None:
        self._tx = transport
        self._store = store
        self._classifier = classifier
        self._profile = profile_name
        self._data_dir = data_dir

    async def consider_interview(self, entry, last) -> None:
        """Назначено собеседование (статус ячейки). Пинг один раз на чат."""
        if not notifications_enabled(self._data_dir):
            return
        await self._emit("interview", "Собеседование назначено", entry, last)

    async def consider_message(self, entry, last) -> None:
        """Последнее сообщение работодателя: контакты → пинг; иначе LLM-позитив → пинг."""
        if not notifications_enabled(self._data_dir):
            return
        if chat_rules.has_contacts(last.text):
            await self._emit("contacts", "Оставлены контакты", entry, last)
            return
        if self._classifier.is_positive(last.text):
            await self._emit("positive", "Позитивный ответ", entry, last)

    async def _emit(self, event: str, title: str, entry, last) -> None:
        """Отправить пинг с дедупом по (чат, событие). Метим только при успехе."""
        key = f"notify:{event}:{entry.id}"
        if self._store.message_seen(key):
            return
        try:
            ok = await self._tx.send(self._format(title, entry, last))
        except Exception:  # noqa: BLE001 — уведомление не должно ронять проход по чату
            logger.exception("Ошибка отправки уведомления {}", key)
            return
        if ok:
            self._store.mark_message(key)
            logger.info("🔔 Уведомление ({}) отправлено: {}", event, entry.employer or entry.id)

    def _format(self, title: str, entry, last) -> str:
        lines = [
            f"🔔 [{self._profile}] {title}",
            f"Работодатель: {entry.employer or '—'}",
            f"Вакансия: {entry.title or '—'}",
        ]
        if last is not None and last.author != "me" and (last.text or "").strip():
            quote = last.text.strip().replace("\n", " ")
            if len(quote) > _QUOTE_MAX:
                quote = quote[:_QUOTE_MAX] + "…"
            lines.append(f"«{quote}»")
        lines.append(f"→ {_CHAT_URL.format(id=entry.id)}")
        return "\n".join(lines)
```

- [ ] **Step 4: Запустить — убедиться, что проходит**

Run: `uv run --group dev pytest tests/test_outcome_notifier.py -v`
Expected: PASS (5 passed)

- [ ] **Step 5: Commit**

```bash
git add src/autopilot/tasks/notifier.py tests/test_outcome_notifier.py
git commit -m "feat(chat): OutcomeNotifier — политика/дедуп/формат TG-уведомлений"
```

---

### Task 5: Проводка — конфиг, сборка в orchestrator, вызовы в `_handle_chat`

**Files:**
- Modify: `src/autopilot/config.py` (Settings.telegram_bot_token, SiteBundle.telegram_chat_id)
- Modify: `src/autopilot/tasks/__init__.py` (экспорт при необходимости)
- Modify: `src/autopilot/orchestrator.py:44-49` (`_build`: собрать нотифаер, передать в ChatResponder)
- Modify: `src/autopilot/tasks/chat.py:54-73` (ChatResponder принимает notifier) и `:156-206` (`_handle_chat`)
- Modify: `.env.example`, `config/config.example.yaml`, `config/hh.yaml`, `config/profiles/bulat.yaml`, `config/profiles/back.yaml`

**Interfaces:**
- Consumes: `TelegramNotifier`, `OutcomeNotifier`, `PositiveClassifier`, `Settings.telegram_bot_token`, `SiteBundle.telegram_chat_id`, `Settings.db_path`, `Settings.profile_name`
- Produces: `ChatResponder(..., notifier: OutcomeNotifier)`

- [ ] **Step 1: Добавить поля конфига**

В `src/autopilot/config.py`, в класс `Settings` после `profile_name` (строка ~63) добавить:

```python
    # Telegram-бот для уведомлений о позитивных исходах чата (общий на все профили).
    # Пустой токен → уведомления выключены. Адресат (chat_id) — per-profile в YAML.
    telegram_bot_token: str = ""
```

В `src/autopilot/config.py`, в класс `SiteBundle` после поля `profile` (строка ~170) добавить:

```python
    # Telegram chat_id адресата уведомлений (СВОЙ у каждого профиля; в оверлее).
    # Пусто → уведомления для профиля выключены.
    telegram_chat_id: str = ""
```

- [ ] **Step 2: Собрать нотифаер в `_build`**

В `src/autopilot/orchestrator.py` добавить импорты вверху (рядом с другими):

```python
from .notify import TelegramNotifier
from .tasks.notifier import OutcomeNotifier
from .tasks.positive import PositiveClassifier
```

В `_build`, перед созданием `chat = ChatResponder(...)` (строка ~45), вставить:

```python
    notifier = OutcomeNotifier(
        TelegramNotifier(settings.telegram_bot_token, bundle.telegram_chat_id),
        store,
        PositiveClassifier(brain),
        settings.profile_name,
        data_dir=settings.db_path.parent,
    )
```

И в вызов `ChatResponder(...)` добавить аргумент `notifier=notifier` (см. Step 3).

- [ ] **Step 3: Принять notifier в ChatResponder**

В `src/autopilot/tasks/chat.py`, в `ChatResponder.__init__` (строка ~54) добавить параметр и поле. Сигнатуру дополнить `notifier` (после `pause_gate`):

```python
        pause_gate: PauseGate | None = None,
        notifier=None,
    ) -> None:
        self._adapter = adapter
        self._store = store
        self._pause = pause_gate
        self._notify = notifier
```

(остальное тело `__init__` без изменений.)

В `orchestrator._build` вызов теперь:

```python
    chat = ChatResponder(
        adapter, brain, store, guard, bundle.prompts,
        form_submit=not settings.dry_run, cv_path=settings.cv_path,
        form_facts=bundle.form_facts, pause_gate=pause_gate, notifier=notifier,
    )
```

- [ ] **Step 4: Вызвать уведомления в `_handle_chat`**

В `src/autopilot/tasks/chat.py`, в `_handle_chat`, ветку собеседования (строки ~188-190) заменить:

```python
        if chat_rules.is_interview(entry.status):
            logger.info("Чат {}: собеседование — не отвечаю", entry.employer or chat_id)
            if self._notify is not None:
                await self._notify.consider_interview(entry, last)
            return ChatState.INTERVIEW
```

Затем после ветки `looks_final` (строка ~193-195), ПЕРЕД `if self._store.message_seen(last.id):` вставить:

```python
        if self._notify is not None:
            await self._notify.consider_message(entry, last)
```

- [ ] **Step 5: Обновить примеры конфигов**

В `.env.example` в конец добавить:

```bash
# --- Telegram-уведомления о позитивных исходах чата (общий бот на все профили) ---
# Токен @BotFather. Пусто → уведомления выключены. chat_id адресата — в config (per-profile).
TELEGRAM_BOT_TOKEN=
```

В `config/config.example.yaml` и `config/hh.yaml` добавить верхнеуровневый ключ (рядом с `contacts:`/`profile:`):

```yaml
# Telegram chat_id адресата уведомлений о позитивных исходах чата (профиль fullstack).
# Узнать id: напишите боту /start и запустите scripts/notify_test.py. Пусто → выключено.
telegram_chat_id: ""
```

В `config/profiles/bulat.yaml` и `config/profiles/back.yaml` добавить в конец:

```yaml
# Telegram chat_id этого профиля (свой аккаунт TG). Пусто → уведомления выключены.
telegram_chat_id: ""
```

- [ ] **Step 6: Проверить, что импорт и сборка не падают**

Run: `uv run python -c "from autopilot.orchestrator import _build; from autopilot.config import Settings, load_site_bundle; print('ok')"`
Expected: печатает `ok` без ошибок импорта.

Run: `uv run --group dev pytest -q`
Expected: все тесты проходят.

- [ ] **Step 7: Commit**

```bash
git add src/autopilot/config.py src/autopilot/orchestrator.py src/autopilot/tasks/chat.py .env.example config/config.example.yaml config/hh.yaml config/profiles/bulat.yaml config/profiles/back.yaml
git commit -m "feat(chat): проводка TG-уведомлений (конфиг + _build + _handle_chat)"
```

---

### Task 6: Диагностический скрипт `notify_test.py` (узнать chat_id / проверить отправку)

**Files:**
- Create: `scripts/notify_test.py`

**Interfaces:**
- Consumes: `Settings`, `load_site_bundle`, `_apply_profile` (из `__main__`), `TelegramNotifier`

- [ ] **Step 1: Написать скрипт**

Создать `scripts/notify_test.py`:

```python
"""Проверка Telegram-уведомлений профиля.

Использование:
  uv run python scripts/notify_test.py [--profile <name>]

Если chat_id профиля пуст — печатает chat.id из getUpdates (напишите боту /start
из нужного аккаунта, затем запустите скрипт). Если задан — шлёт тестовое сообщение.
"""
import argparse
import asyncio

import httpx

from autopilot.__main__ import _apply_profile
from autopilot.config import Settings, load_site_bundle
from autopilot.notify import TelegramNotifier


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", default=None)
    args = parser.parse_args()

    settings = Settings()
    overlay = _apply_profile(settings, args.profile)
    bundle = load_site_bundle(settings.config_path, overlay)
    token = settings.telegram_bot_token
    chat_id = bundle.telegram_chat_id

    if not token:
        print("TELEGRAM_BOT_TOKEN пуст в .env — заполните и повторите.")
        return
    if not chat_id:
        print(f"telegram_chat_id профиля «{settings.profile_name}» пуст.")
        print("Напишите боту /start из нужного аккаунта, затем ищем chat.id:")
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"https://api.telegram.org/bot{token}/getUpdates"
            )
        for upd in resp.json().get("result", []):
            chat = (upd.get("message") or {}).get("chat") or {}
            if chat:
                print(f"  chat.id={chat.get('id')}  ({chat.get('username') or chat.get('title')})")
        print("Впишите нужный id в telegram_chat_id профиля.")
        return

    ok = await TelegramNotifier(token, chat_id).send(
        f"🔔 Тест уведомлений автопилота (профиль {settings.profile_name})"
    )
    print("Отправлено." if ok else "Не удалось отправить — проверьте токен/chat_id.")


asyncio.run(main())
```

- [ ] **Step 2: Проверить, что скрипт запускается (без токена — печатает подсказку)**

Run: `uv run python scripts/notify_test.py --profile bulat`
Expected: печатает либо подсказку про пустой chat_id/getUpdates, либо (если .env заполнен и боту написали) строки `chat.id=...`. Ошибок трейсбека быть не должно.

- [ ] **Step 3: Commit**

```bash
git add scripts/notify_test.py
git commit -m "feat: scripts/notify_test.py — узнать chat_id и проверить отправку"
```

---

### Task 7: Виджет здоровья — кнопка-тумблер «🔔 Уведомления» (репо `health-widget`, Rust)

> Работа в ДРУГОМ репозитории: `~/projects/health-widget`. Все пути ниже — относительно него.

**Files:**
- Create: `src/pilot_notify.rs`
- Modify: `src/main.rs` (объявить модуль; поле App; refresh в maybe_reload; кнопка в секции «Автопилот»)

**Interfaces:**
- Consumes: `self.cfg.autopilot_dir` (`PathBuf`), `serde_json` (уже в зависимостях)
- Produces: `pilot_notify::read_enabled(data_dir: &Path) -> bool`, `pilot_notify::set_enabled(data_dir: &Path, value: bool) -> std::io::Result<()>`

- [ ] **Step 1: Написать модуль флага с тестом**

Создать `~/projects/health-widget/src/pilot_notify.rs`:

```rust
//! Тумблер TG-уведомлений автопилота: общий флаг `data/notify.json`
//! (`{"enabled": bool}`). Автопилот читает его перед отправкой; виджет — пишет.
//! Нет файла/битый JSON → включено (fail-open), как в автопилоте.

use std::path::{Path, PathBuf};

fn flag_path(data_dir: &Path) -> PathBuf {
    data_dir.join("notify.json")
}

/// Включены ли уведомления. Нет файла/битый JSON → true.
pub fn read_enabled(data_dir: &Path) -> bool {
    match std::fs::read_to_string(flag_path(data_dir)) {
        Ok(s) => serde_json::from_str::<serde_json::Value>(&s)
            .ok()
            .and_then(|v| v.get("enabled").and_then(|e| e.as_bool()))
            .unwrap_or(true),
        Err(_) => true,
    }
}

/// Записать состояние тумблера в `data/notify.json`.
pub fn set_enabled(data_dir: &Path, value: bool) -> std::io::Result<()> {
    if let Some(parent) = flag_path(data_dir).parent() {
        std::fs::create_dir_all(parent)?;
    }
    std::fs::write(flag_path(data_dir), format!("{{\"enabled\":{value}}}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn missing_file_means_enabled() {
        let dir = std::env::temp_dir().join("hw_notify_missing");
        let _ = std::fs::remove_dir_all(&dir);
        assert!(read_enabled(&dir));
    }

    #[test]
    fn roundtrip() {
        let dir = std::env::temp_dir().join("hw_notify_roundtrip");
        let _ = std::fs::remove_dir_all(&dir);
        set_enabled(&dir, false).unwrap();
        assert!(!read_enabled(&dir));
        set_enabled(&dir, true).unwrap();
        assert!(read_enabled(&dir));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
```

- [ ] **Step 2: Объявить модуль и запустить тест**

В `~/projects/health-widget/src/main.rs` в блок объявлений модулей (после `mod pilot_stats;`, строка ~26) добавить:

```rust
mod pilot_notify;
```

Run: `cd ~/projects/health-widget && cargo test pilot_notify`
Expected: PASS (2 passed).

- [ ] **Step 3: Добавить кэш-поле в App и инициализацию**

В `~/projects/health-widget/src/main.rs`, в `struct App` рядом с `pilot_scan` (строка ~140) добавить поле:

```rust
    /// Общий тумблер TG-уведомлений автопилота (из data/notify.json).
    pilot_notify_on: bool,
```

В `App::new` (строка ~151), там где инициализируются pilot-поля, добавить:

```rust
        let pilot_notify_on = pilot_notify::read_enabled(&cfg.autopilot_dir.join("data"));
```

и включить `pilot_notify_on` в конструктор структуры `App { ... }` (рядом с `pilot_scan`).

- [ ] **Step 4: Обновлять флаг в maybe_reload**

В `~/projects/health-widget/src/main.rs`, в методе, где перечитывается scan.json (строка ~474, после `let scan_path = ...` / обновления `self.pilot_scan`), добавить:

```rust
        // Тумблер уведомлений (дёшево — читаем на каждой перезагрузке метрик).
        self.pilot_notify_on =
            pilot_notify::read_enabled(&self.cfg.autopilot_dir.join("data"));
```

- [ ] **Step 5: Добавить кнопку в секцию «Автопилот»**

В `~/projects/health-widget/src/main.rs`, в `section(ui, "🤖 Автопилот", |ui| { ... })`, после горизонтального ряда с тумблерами фаз (после блока `💬 Чат` / `📨 Отклики`, ориентир — строка ~880), добавить новый ряд:

```rust
                        ui.add_space(2.0);
                        ui.horizontal(|ui| {
                            let on = self.pilot_notify_on;
                            let label = if on {
                                "🔔 Уведомления: вкл"
                            } else {
                                "🔕 Уведомления: выкл"
                            };
                            if ui
                                .selectable_label(on, label)
                                .on_hover_text(
                                    "TG-пинги о собеседовании/контактах/позитиве в чате \
                                     (общий тумблер на все профили)",
                                )
                                .clicked()
                            {
                                let data_dir = self.cfg.autopilot_dir.join("data");
                                if let Err(e) = pilot_notify::set_enabled(&data_dir, !on) {
                                    log::warn!("notify.json write failed: {e}");
                                } else {
                                    self.pilot_notify_on = !on;
                                }
                            }
                        });
```

> Примечание: если в проекте нет крейта `log`, замените `log::warn!` на `eprintln!` (сверьтесь с тем, как логируют соседние строки в main.rs).

- [ ] **Step 6: Собрать виджет**

Run: `cd ~/projects/health-widget && cargo build`
Expected: сборка успешна (warnings допустимы, errors — нет).

- [ ] **Step 7: Commit (в репо health-widget)**

```bash
cd ~/projects/health-widget
git add src/pilot_notify.rs src/main.rs
git commit -m "feat(pilot): кнопка-тумблер TG-уведомлений автопилота"
```

---

## Self-Review

**Spec coverage:**
- Поводы (собес/контакты/позитив-LLM) → Task 1 (предикаты), Task 2 (LLM), Task 4 (политика). ✓
- «Живой рекрутёр сам по себе не повод» → в `_handle_chat` `consider_message` стоит ДО ветки HUMAN, но шлёт только при contacts/positive; нейтральное сообщение человека не триггерит. ✓ (Task 5 Step 4)
- Side-effect, маршрутизация не меняется → Task 5 Step 4 (ветки возвращают те же ChatState). ✓
- Один бот + chat_id per-profile → Task 5 Steps 1,5. ✓
- Дедуп (чат, событие), метка только при успехе → Task 4 `_emit` + тесты. ✓
- Транспорт fail-safe, no-op без токена/chat_id → Task 3 + тесты. ✓
- Глобальный тумблер notify.json, fail-open → Task 3 (Python) + Task 7 (Rust). ✓
- Формат: кратко + ссылка hh.ru/chat/<id> → Task 4 `_format` + тест. ✓
- httpx явно в deps → Task 3 Step 1. ✓
- Диагностика/getUpdates → Task 6. ✓
- Кнопка на виджете, общий тумблер → Task 7. ✓

**Placeholder scan:** плейсхолдеров вида TBD/«добавьте обработку ошибок» нет — весь код приведён. `<name>`/`<event>`/`<chat_id>` — это шаблоны строк/путей, не пропуски. ✓

**Type consistency:** `consider_interview(entry, last)` и `consider_message(entry, last)` — сигнатуры совпадают между Task 4, тестами и вызовами в Task 5. `TelegramNotifier.send`/`.enabled`, `notifications_enabled`/`set_notifications_enabled`, `read_enabled`/`set_enabled` — имена одинаковы во всех задачах. Ключ дедупа `notify:<event>:<chat_id>` един. ✓

## Замечания к живой проверке (после реализации)
- Deep-link `https://hh.ru/chat/<id>`: открыть присланную ссылку — если hh не переходит в конкретный диалог, сменить `_CHAT_URL` на `https://hh.ru/chat`.
- Реальный chat_id получить через `scripts/notify_test.py` (Task 6), вписать в конфиги профилей.
- Позиции строк в `main.rs`/`chat.py` — ориентиры; сверяйтесь с актуальным файлом (репозиторий живой).
