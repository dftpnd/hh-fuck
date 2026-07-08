# Спек: Telegram-уведомления о позитивных исходах в чате

Дата: 2026-07-08

## Проблема

Проход по чатам (`ChatResponder`) сейчас молча игнорирует позитивные исходы:
назначенное собеседование (`INTERVIEW`), сообщение живого рекрутёра (`HUMAN`),
оставленные контакты для связи. Пользователь узнаёт о них, только вручную открыв
hh-чат. Нужно, чтобы бот сам пинговал в Telegram, когда появился повод
подключиться человеку — **для каждого профиля в свой Telegram**.

## Решение (сводка)

Уведомление — **чистый побочный эффект**: существующие ветки маршрутизации
`_handle_chat` возвращают ровно те же `ChatState`, что и раньше; добавляется только
пинг в ТГ. Это минимизирует риск для рабочего флоу откликов/ответов.

Один общий бот (токен в `.env`), адресат (`chat_id`) — у каждого профиля свой
(в config-оверлее). Токен уже задан пользователем в `.env`
(`TELEGRAM_BOT_TOKEN`, файл gitignored).

## Поводы уведомить

1. **Собеседование** — статус ячейки списка == «Собеседование»
   (`chat_rules.is_interview`). Уже определяется, сейчас логируется и
   пропускается — добавляем пинг.
2. **Оставлены контакты** — в последнем сообщении работодателя есть телефон,
   `@telegram`, e-mail или ссылка на созвон/мессенджер. Чистая регулярка
   `chat_rules.has_contacts(text)`, без LLM.
3. **Прочий позитив (LLM)** — по образцу `RejectionClassifier`: дешёвый
   keyword-гейт `chat_rules.positive_keyword_hit(text)` («пригласить», «оффер»,
   «созвон», «готовы предложить», «свяжемся», «понравил», «пройти собеседование»…)
   → и только при попадании LLM подтверждает, что это реальный позитивный исход
   (приглашение/интерес/оффер), а не рутинный вопрос бота-анкеты. Так не шлём
   спам на каждый ход бота-ассистента.

**Живой рекрутёр сам по себе — НЕ повод** (по решению пользователя). Нейтральное
сообщение человека пинга не даёт; уведомим, только если оно попало в «контакты»
или в LLM-позитив. Ветка `HUMAN` продолжает вести пользователь сам.

## Компоненты

### `src/autopilot/notify.py` → `TelegramNotifier` (транспорт)
- `async send(text: str) -> bool` — POST на
  `https://api.telegram.org/bot<token>/sendMessage` (`chat_id`, `text`,
  `disable_web_page_preview=false`) через `httpx.AsyncClient`, таймаут ~10с.
- Всё в try/except: сбой сети/API логируется и возвращает `False`, **не роняет**
  проход по чатам.
- Пустой `token` или `chat_id` → `enabled=False`, `send` — no-op, возвращает
  `False` (уведомления просто выключены; на dev-профиле без chat_id ничего не
  ломается).
- Ничего не знает про hh/чаты — только шлёт текст.
- В этом же модуле — свободные функции флага тумблера:
  `notifications_enabled(data_dir)` / `set_notifications_enabled(data_dir, bool)`
  (см. раздел «Глобальный тумблер»).

### `src/autopilot/tasks/positive.py` → `PositiveClassifier`
Зеркало `rejection.py`: `is_positive(text) -> bool`. Без keyword-совпадения
(`positive_keyword_hit`) LLM не зовём. При попадании — `brain.complete_json`
с промптом «это позитивный исход отклика (приглашение/интерес/оффер/просьба
связаться), а не рутинный вопрос анкеты?». Сбой LLM → `False` (лучше пропустить,
чем ложный пинг).

### `src/autopilot/tasks/notifier.py` → `OutcomeNotifier` (политика + дедуп + формат)
Держит `TelegramNotifier`, `Store`, `PositiveClassifier`, `profile_name`, путь
`data_dir` (для флага вкл/выкл).
- `async consider_interview(entry, last) -> None` — событие `interview`
  (`last` — последнее сообщение, для цитаты в тексте; может быть нашим — тогда
  строку-цитату опускаем).
- `async consider_message(entry, last) -> None` — сначала `has_contacts(last.text)`
  → событие `contacts`; иначе `PositiveClassifier.is_positive(last.text)` →
  событие `positive`. За один вызов максимум одно уведомление.
- **Глобальный тумблер (кнопка виджета).** Перед любой отправкой проверяем
  `notifications_enabled(data_dir)` (см. ниже). Выключено → тихо выходим (LLM
  для `positive` тоже не зовём — экономия). Проверка на каждый `consider_*`
  (свежее чтение файла), чтобы тумблер из виджета действовал без рестарта.
- **Дедуп** через существующие `Store.message_seen`/`Store.mark_message` по
  синтетическому ключу `notify:<event>:<chat_id>` — одно уведомление на
  (чат, событие), новой таблицы не заводим. Ключ помечается только после
  успешной отправки (`send` вернул `True`), чтобы при сбое сети повторить в
  следующем проходе.
- Формат сообщения (кратко + ссылка):
  ```
  🔔 [<profile>] <Заголовок повода>
  Работодатель: <employer>
  Вакансия: <title>
  «<обрезанный текст последнего сообщения>»
  → https://hh.ru/chat/<chat_id>
  ```
  Заголовки: собеседование → «Собеседование назначено»; контакты → «Оставлены
  контакты»; позитив → «Позитивный ответ». Тег `[<profile>]` полезен даже при
  разных chat_id.

### `chat_rules.py` (чистые предикаты, тестируемые без I/O)
- `has_contacts(text) -> bool` — регулярки на телефон (RU-форматы), `@username`
  (телеграм, длина ≥5), e-mail, ссылки `t.me/`, `wa.me/`, `https?://…` на
  мессенджер/созвон. Точность важнее полноты (лишний пинг терпимее, чем спам).
- `positive_keyword_hit(text) -> bool` — дешёвый гейт из списка `_POSITIVE_MARKERS`.

## Точки интеграции

### `tasks/chat.py :: _handle_chat`
Порядок веток не меняется; добавляются два вызова-side-effect, обёрнутые так,
что сбой уведомления не влияет на возвращаемый `ChatState`:
- В ветке `is_interview` — `await self._notify.consider_interview(entry, last)`
  перед `return ChatState.INTERVIEW`.
- После `looks_final`, **до** `message_seen(last.id)` —
  `await self._notify.consider_message(entry, last)`. До `message_seen`, чтобы на
  первом же появлении сообщения (в т.ч. которое дальше уйдёт в `HUMAN`) пинг
  случился; повторов не будет — дедуп внутри `OutcomeNotifier`.

`ChatResponder.__init__` принимает `notifier: OutcomeNotifier` и сохраняет как
`self._notify`.

### `orchestrator.py :: _build`
Собрать `TelegramNotifier(settings.telegram_bot_token, bundle.telegram_chat_id)`
→ `OutcomeNotifier(transport, store, PositiveClassifier(brain),
settings.profile_name, data_dir=settings.db_path.parent)`
→ передать в `ChatResponder`.

## Конфиг

- `.env` / `Settings`: `telegram_bot_token: str = ""` (env `TELEGRAM_BOT_TOKEN`).
  Уже добавлено в `.env`; добавить строку в `.env.example`.
- `SiteBundle`: `telegram_chat_id: str = ""` (скаляр верхнего уровня). Накладывается
  per-profile штатным `_deep_merge` из оверлея. Заполнить:
  - `config/config.example.yaml`, `config/hh.yaml` — с комментарием-примером;
  - `config/profiles/bulat.yaml`, `config/profiles/back.yaml` — плейсхолдер.
  У профиля `fullstack` chat_id живёт в базовом `config/config.yaml` (gitignored,
  правит пользователь).

## Глобальный тумблер вкл/выкл (флаг-файл)

Один общий тумблер на все профили (по решению пользователя). Механизм — файл
`data/notify.json` (`{"enabled": bool}`) рядом с БД (`db_path.parent`, у всех
профилей это общий `data/`, как `scan.json`).
- `notify.py :: notifications_enabled(data_dir) -> bool` — читает файл; **нет
  файла → включено** (bot работает из коробки, как только задан chat_id; тумблер
  нужен, чтобы приглушить). Битый JSON → включено (fail-open).
- `notify.py :: set_notifications_enabled(data_dir, bool)` — для CLI-хелпера
  (на случай без виджета). Виджет пишет файл сам.

## Виджет здоровья — кнопка тумблера (отдельный репо `health-widget`, Rust/egui)

Это **отдельный под-проект** в `~/projects/health-widget` (Rust, egui,
KDE Plasma). Autopilot-код его не импортирует — связь только через файл
`data/notify.json`.
- Новый модуль `src/pilot_notify.rs`: `read_enabled(data_dir) -> bool` и
  `set_enabled(data_dir, bool)` (пишет `{"enabled": …}`). Путь —
  `config.autopilot_dir.join("data").join("notify.json")`.
- В `src/main.rs`, в секции `🤖 Автопилот`, рядом с тумблерами фаз — добавить
  `selectable_label` «🔔 Уведомления» с состоянием из `read_enabled` и
  hover-подсказкой. Клик → инвертирует флаг через `set_enabled`. Отражает
  вкл/выкл (подсветка selectable). Состояние читаем на перерисовке (дёшево).
- Кнопка **не** зависит от того, запущена ли фаза чата: тумблер — про будущие
  уведомления, автопилот подхватит флаг на следующем `consider_*`.

## Deep-link на чат

`https://hh.ru/chat/<chat_id>`. Проверить вживую: если hh не открывает конкретный
диалог по URL — фолбэк на `https://hh.ru/chat` (константа в `OutcomeNotifier`,
поменять в одном месте).

## Зависимости

- `httpx` добавить явно в `pyproject.toml` (сейчас есть транзитивно через `openai`).

## Диагностика / получение chat_id

`scripts/notify_test.py [--profile <name>]`:
1. Читает токен из `.env`, `chat_id` из config выбранного профиля.
2. Если `chat_id` пуст — зовёт `getUpdates` и печатает найденные `chat.id`
   (пользователь пишет боту `/start` из нужного аккаунта → скрипт показывает id →
   пользователь вписывает его в оверлей).
3. Если `chat_id` задан — шлёт тестовое сообщение (проверка токена/адресата).

## Тестирование / проверка

Юнит-тестов в репо нет — следуем стилю проекта (диагностические скрипты):
- Чистые предикаты `has_contacts` / `positive_keyword_hit` — точечная проверка на
  строках (позитив/телефон/телеграм/e-mail vs нейтральный текст) прямым прогоном.
- `TelegramNotifier` с пустым токеном — no-op (не шлёт, возвращает `False`).
- Живая проверка: `scripts/notify_test.py` шлёт сообщение реальным ботом.
- End-to-end на живой сессии чата — по возможности (зависит от реального
  собеседования/контактов у работодателя).

## Вне scope

- Двусторонний бот (команды из ТГ боту) — не делаем, только исходящие пинги.
- Хранение chat_id в БД — держим в config (как остальные per-profile поля).
- Уведомления об откликах/отказах — только позитивные исходы чата.
