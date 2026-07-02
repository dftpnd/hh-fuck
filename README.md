# work-autopilot

Автоматизация рутинной работы на сайте: **отвечает в чате** и **ищет объявления и
откликается** на них — от вашего лица, используя вашу локальную LLM (Qwen3 через vLLM).

Сайт без API → работаем через реальный браузер (Playwright). Логин сохраняется
в persistent-профиле, авторизуетесь один раз.

## Стек

- **Python 3.12**
- **Playwright** — управление браузером (persistent-профиль = сохранённый логин)
- **vLLM + Qwen3-14B** по OpenAI-совместимому API (тот же, что в `mc-llm-bot`);
  `enable_thinking=false` включён принудительно — иначе Qwen3 отвечает пустотой
- **SQLite** — дедуп (не отвечать/откликаться дважды)
- **APScheduler** — периодические проходы
- **Docker + docker-compose** (без Kubernetes)

## Архитектура

```
orchestrator (asyncio + APScheduler)
 ├─ ChatResponder  — читает новые сообщения → Qwen → ответ
 └─ ListingHunter  — ищет объявления → фильтр+релевантность (Qwen) → отклик
        через:
        SiteAdapter (селекторы сайта, config.yaml)
        BrowserSession (Playwright, persistent profile)
        QwenBrain (vLLM)
        Store (SQLite, дедуп)
        ActionGuard (dry_run / approval)
```

## Предохранители

По умолчанию `DRY_RUN=true` и `REQUIRE_APPROVAL=true`: бот **генерит и показывает**
предлагаемый текст, но ничего не отправляет. Проверьте качество ответов и селекторы,
затем в `.env` переключите на боевой режим.

## Быстрый старт

```sh
# 1. зависимости (локально, для логина и отладки)
python -m venv .venv && . .venv/bin/activate
pip install -e .
playwright install chromium

# 2. конфиги
cp .env.example .env                       # проверьте LLM_BASE_URL и SITE_URL
cp config/config.example.yaml config/config.yaml   # ЗАПОЛНИТЕ селекторы под сайт

# 3. авторизация (откроется окно браузера — залогиньтесь руками)
autopilot login

# 4. один тестовый проход (dry-run, ничего не отправит)
autopilot once

# 5. постоянная работа
autopilot run
```

## Docker

Логиниться удобнее локально (нужно окно браузера), профиль лежит в `./data` и
монтируется в контейнер. После логина:

```sh
docker compose build
docker compose up -d       # для боевого режима поставьте REQUIRE_APPROVAL=false в .env
docker compose logs -f
```

## hh.ru (готовый адаптер)

Для hh.ru есть выделенный адаптер `src/autopilot/site/hh.py` — авто-отклики на
вакансии с сопроводительным письмом (Qwen оценивает релевантность и пишет письмо).
Чат работодателей в этой версии **не** автоматизируется.

```sh
cp config/hh.yaml config/config.yaml   # затем отредактируйте под себя
```

В `config/config.yaml`:
- `site.name: hh` — включает `HhAdapter` (селекторы hh уже зашиты в коде, `selectors` в YAML не нужны);
- `site.listings_url` — вставьте URL своей поисковой выдачи с hh (настройте фильтры на сайте, сортировку «по дате», скопируйте адрес);
- `listings_filter` — ключевые слова и лимит откликов за проход;
- `prompts.listing_system` / `listing_relevance` — впишите **свой профиль соискателя**.

Логин: `autopilot login` откроет `hh.ru`, авторизуйтесь руками (профиль сохранится).
Затем `autopilot once` (в dry-run сначала покажет предлагаемые письма, ничего не
отправляя). hh включает анти-бот/капчу — не ставьте слишком частый опрос
(`listings_poll_seconds`), заходите под реальным профилем.

> Селекторы hh (`data-qa`) стабильны, но hh иногда меняет вёрстку. Если отклики
> перестанут проходить — сверьте класс `_Sel` в `site/hh.py` с живым DOM.

## Что докрутить под конкретный сайт (для других сайтов)

1. **Селекторы** в `config/config.yaml` — под реальную вёрстку чата и объявлений.
2. В `src/autopilot/site/example_site.py` — места с `TODO` (как извлекать id/автора),
   если у сайта есть настоящие id элементов.
3. **Промпты** в `config/config.yaml` — под ваш стиль и ваш профиль соискателя.
4. Фильтр объявлений (`listings_filter`) — ключевые слова и лимит откликов за проход.
```
