# Детект недоступной для отклика вакансии (forceQuickResponse) — Design

**Дата:** 2026-07-24
**Репозиторий:** work-autopilot
**Затрагивает:** `src/autopilot/site/hh_listings.py`, `src/autopilot/site/base.py`, `src/autopilot/tasks/listings.py`, `src/autopilot/store.py`, `tests/`

## Проблема

При отклике автопилот идёт на `https://hh.ru/applicant/vacancy_response?vacancyId={vid}`
(`hh_selectors.py:30`, `Sel.response_url`). В последнее участились вакансии, для которых
hh вместо формы отклика делает редирект на `https://hh.ru/vacancy/{id}?forceQuickResponse=true`
и показывает модалку логина «Поиск работы / Войдите как пользователь».

Бот при этом **авторизован** — разлогина нет. Недоступна сама вакансия (закрыта/ограничена
работодателем), доступ на просмотр/отклик снят. Семантически это тот же случай, что 403/404
в обогащении (`enrich.py` → `VacancyUnavailable` → `mark_unavailable`): «недоступна всем».

### Текущее (неверное) поведение

В `respond_to_listing` (`hh_listings.py:162`) ни одна из проверок не ловит этот экран:
капча (URL не `/account/captcha`), `_daily_limit_reached`, `_already_responded`,
`_likely_rejection`, блок вопросов — все мимо. Управление доходит до
`_fill_letter_or_raise` (`hh_listings.py:224`): поля письма на модалке нет → `PWTimeout`
→ **перезагрузка страницы** → снова модалка → `PWTimeout` → дамп textarea в лог →
`raise NoCoverLetterField`. Вызывающий `apply_from_queue` (`listings.py:285`) логирует
«✋ Без сопроводительного не откликаюсь» и берёт следующую вакансию — где та же картина.

Итог: каждая такая вакансия впустую крутит reload + дамп («спам» в логах), остаётся в
пуле и всплывёт в следующем проходе снова. Нет пометки, нет чистого выхода.

## Цель

Распознавать этот экран по URL, аккуратно выходить из вакансии (без reload/дампа),
помечать её недоступной глобально и продолжать проход. Не прерывать проход (бот
авторизован — это проблема отдельной вакансии, а не сессии).

## Дизайн

### 1. Обнаружение по URL

Хелпер в `HhListingsOps` (`hh_listings.py`):

```python
def _response_unavailable(self) -> bool:
    return "forceQuickResponse" in self._page.url
```

Успешная форма остаётся на `/applicant/vacancy_response?vacancyId=…`; редирект на
`…forceQuickResponse=true` — однозначный сигнал недоступности.

### 2. Точка проверки в `respond_to_listing`

Вставить **после** капча-ветки (капча — тоже редирект, остаётся первой проверкой) и
**до** `_daily_limit_reached` — то есть до всех проверок формы, чтобы не дойти до
`_fill_letter_or_raise` с его reload/дампом:

```python
if self._response_unavailable():
    logger.info("hh: '{}' — forceQuickResponse (недоступна для отклика)", listing.title)
    raise ResponseUnavailable(listing.title)
```

Итоговый порядок: captcha → **ResponseUnavailable** → daily_limit → already_responded
→ likely_rejection → questions → letter → submit.

### 3. Новое исключение

В `base.py`, рядом с `DailyLimitReached`/`CaptchaUnsolved`:

```python
class ResponseUnavailable(Exception):
    """hh увёл форму отклика на forceQuickResponse — вакансия недоступна для отклика
    (закрыта/ограничена работодателем), хотя сессия авторизована. Не проблема прохода:
    помечаем вакансию unavailable (недоступна всем) и продолжаем со следующей."""
```

Импортировать в `hh_listings.py` (список импортов из `.base`).

### 4. Обработка в `apply_from_queue`

Новый `except` в `listings.py` (порядок среди прочих `except` не критичен; без `break`):

```python
except ResponseUnavailable:
    self._store.mark_unavailable(vid)
    logger.info("🚫 hh: «{}» недоступна для отклика — помечаю снятой", title)
```

Импортировать `ResponseUnavailable` в `listings.py`.

### 5. Убрать из пула глобально

`store.mark_unavailable(vid)` (`store.py:445`) уже ставит `unavailable = 1`. Но
`candidates_for` (`store.py:402`) этот флаг игнорирует — фильтрует только по `applications`
и группам, поэтому помеченная вакансия всплыла бы снова. Добавить в SQL-запрос
`candidates_for` условие:

```
AND q.unavailable = 0
```

Так вакансия исчезает из пула откликов для **всех** профилей (и уже не мешает enrich).
Это единственная правка семантики выборки; поведение остальных полей не меняется.

### 6. Тесты

- `tests/` (рядом с `test_apply_captcha.py`): фейковая страница отклика с URL,
  содержащим `forceQuickResponse=true` →
  - `respond_to_listing` кидает `ResponseUnavailable`;
  - `apply_from_queue` вызывает `store.mark_unavailable(vid)`;
  - проход **не** прерывается — следующая вакансия обрабатывается;
  - reload/`_fill_letter_or_raise` не вызывается (нет `NoCoverLetterField`).
- `store`: `candidates_for` не возвращает строки с `unavailable = 1`.

## Что осознанно НЕ делаем (YAGNI)

- **Ретрай недоступной вакансии через N дней.** Помечаем глобально `unavailable`,
  как и ветка enrich-403; если hh когда-нибудь вернёт её доступной — не попробуем.
  Для «недоступна всем» это приемлемо. Отложенный ретрай — отдельная история.
- **TG-пинг.** Это ожидаемая массовая ситуация, а не инцидент сессии (в отличие от
  капчи/разлогина) — пинговать не нужно, достаточно лог-строки и пометки в базе.
- **Отдельный статус в `applications`.** Пул чистим через `queue.unavailable`, а не
  через запись «псевдо-отклика» на профиль.
