"""CLI автопилота.

Команды:
  autopilot login   — открыть браузер (headful) для ручной авторизации на сайте.
                      Логин сохранится в persistent-профиле, повторно не нужен.
  autopilot login-google — разовый вход в Google (для гугл-форм с обязательным входом).
  autopilot once    — один проход (чат + объявления). Для отладки селекторов.
  autopilot run --chat [--chat-once] — только чаты (одно окно). Без флага крутится
                      постоянно (проход, пауза, повтор), с --chat-once — один проход
                      и выход.
  autopilot run --scan [--group N] — разовый скан: группы N или всех групп подряд, и выход.
  autopilot run --enrich — обогатить пул целиком: пачками добрать по необогащённым
                      вакансиям полное описание + дату публикации + вектор от полного
                      текста, пока не закончатся, и выход.
  autopilot run --judge [--rejudge] — оценить заголовки LLM-судьёй и выход. Браузер
                      не нужен. Судится ШОРТЛИСТ (кандидаты на отклик), а не весь пул.
                      Гнать после скана и обогащения. --rejudge — сбросить старые
                      баллы и переоценить (после правки target_role профиля).
  autopilot run --apply — постоянная работа: разбирать очередь скана (одно окно).
                      Старт фазы сам судит шортлист (как --judge): без вердикта
                      отклика не будет, поэтому отдельной кнопкой это гнать не нужно.
  autopilot summary --profile <name> [--since <iso>] — JSON-сводка профиля в stdout
                      (счётчики за ход/всё время, новые вакансии по группам, топ, лимит).
                      Только SQL по autopilot.db, без браузера и без torch — для виджета.
  autopilot chats [--json] [--profile <name>] — чаты, ждущие моего ответа: без флага
                      открыть их в браузере (окно на аккаунт, вкладка на чат) и держать
                      окна, пока не закрою; с --json — только список в stdout (для виджета).
  autopilot cleanup — выйти из чатов с отказом и старше 2 недель (--dry: только показать).
  autopilot fill-form --url <ссылка> [--no-submit] — разовый прогон агента по форме
                      работодателя без ожидания письма (для живой отладки).

  Фазы (чат / скан / отклики) запускаются по отдельности (вручную/кнопками виджета):
  один браузер-профиль → один процесс, одно окно. Совмещённого режима нет. Скан
  наполняет очередь по группам, отклики её разбирают.
"""
from __future__ import annotations

import argparse
import asyncio
import signal
import sys
from pathlib import Path

from loguru import logger

from .config import DEFAULT_PROFILE, Settings, load_site_bundle, profile_browser_dir
from .logging_setup import setup_logging
from .store import Store


def _apply_profile(settings: Settings, profile: str | None) -> Path | None:
    """Настроить браузер-профиль и config-оверлей под профиль соискателя (аккаунт).

    БД вакансий ОБЩАЯ на все профили (data/autopilot.db): сканим пул один раз,
    дедуп/лимит/счётчики откликов — по профилю (колонка profile в applications).
    По профилю различается только:
      * аккаунт браузера (свой логин hh) — data/profiles/<name>/browser-profile;
      * резюме/контакты (config-оверлей config/profiles/<name>.yaml).
    fullstack (или без флага) — базовый: залогиненный data/browser-profile и
    базовый config.yaml (без оверлея).
    """
    name = profile or DEFAULT_PROFILE
    settings.profile_name = name
    settings.browser_profile_dir = profile_browser_dir(settings, name)
    overlay = settings.config_path.parent / "profiles" / f"{name}.yaml"
    logger.info("Профиль {}: браузер {}", name, settings.browser_profile_dir)
    return overlay


async def _login(settings: Settings, url: str) -> None:
    from .browser import BrowserSession
    # headless принудительно выключаем: логинимся руками
    async with BrowserSession(
        settings.browser_profile_dir, headless=False, slow_mo_ms=settings.browser_slow_mo_ms
    ) as session:
        page = await session.page()
        await page.goto(url)
        logger.info(
            "Авторизуйтесь в открытом окне. Когда закончите — нажмите Enter здесь."
        )
        await asyncio.to_thread(input, "")


async def _run_signalled(coro) -> None:
    """Крутить бесконечную задачу, гасящуюся по SIGTERM/SIGINT.

    По умолчанию SIGTERM убивает Python без разворачивания finally, и persistent-профиль
    Chromium остался бы залоченным. Ловим сигнал → отменяем задачу → отрабатывает
    `__aexit__` у BrowserSession (браузер закрывается, профиль освобождается).
    """
    loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(coro)
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, task.cancel)
        except NotImplementedError:  # напр. не-Unix — тогда только KeyboardInterrupt
            pass
    try:
        await task
    except asyncio.CancelledError:
        logger.info("Остановка по сигналу — закрываю браузер")


def main() -> None:
    parser = argparse.ArgumentParser(prog="autopilot")
    parser.add_argument(
        "command",
        choices=[
            "login", "login-google", "once", "run", "summary", "cleanup", "reply-hr",
            "fill-form", "chats",
        ],
        help="что делать",
    )
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument(
        "--dry", action="store_true",
        help="cleanup: только показать список чатов на выход, ничего не закрывая",
    )
    parser.add_argument(
        "--chat", action="store_true",
        help="run: вести только чаты (одно окно). Взаимоисключающе с --apply",
    )
    parser.add_argument(
        "--chat-once", action="store_true",
        help="run --chat: один проход по чатам и выход, без ожидания следующего прохода",
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="run: разбирать очередь скана — откликаться (одно окно)",
    )
    parser.add_argument(
        "--scan", action="store_true",
        help="run: разовый скан в очередь и выход (одной группы через --group или всех)",
    )
    parser.add_argument(
        "--enrich", action="store_true",
        help="run: разово обогатить пул (полное описание + дата + вектор) и выход",
    )
    parser.add_argument(
        "--judge", action="store_true",
        help="run: оценить заголовки шортлиста LLM-судьёй и выход (без браузера)",
    )
    parser.add_argument(
        "--rejudge", action="store_true",
        help="run --judge: сбросить баллы заголовков профиля и оценить их заново "
             "(нужно после правки target_role)",
    )
    parser.add_argument(
        "--group", default=None,
        help="run --scan: имя группы поиска (без него — сканируются все группы)",
    )
    parser.add_argument(
        "--json", action="store_true",
        help="chats: напечатать список ждущих чатов в stdout и выйти, не открывая браузер",
    )
    parser.add_argument("--url", default="", help="ссылка на форму для команды fill-form")
    parser.add_argument(
        "--no-submit", action="store_true",
        help="fill-form: заполнить, но не нажимать отправку",
    )
    parser.add_argument(
        "--since", default=None,
        help="summary: ISO-время старта хода (окно «за цикл»)",
    )
    parser.add_argument(
        "--profile", default=None,
        help="профиль соискателя (аккаунт): своя папка браузера/БД в "
             "data/profiles/<name> и оверлей config/profiles/<name>.yaml поверх "
             "базового config.yaml. fullstack/без флага — базовый конфиг и legacy-пути.",
    )
    args = parser.parse_args()

    setup_logging(args.log_level)
    settings = Settings()
    # Профиль настраивается до любой команды: login открывает браузер выбранного
    # аккаунта, run/scan-status работают с его БД, конфигом и счётчиками.
    overlay = _apply_profile(settings, args.profile)

    if args.command == "login":
        asyncio.run(_login(settings, settings.site_url))
        return
    if args.command == "login-google":
        # разовый вход в Google в профиль бота — нужен для гугл-форм с обязательным входом
        asyncio.run(_login(settings, "https://accounts.google.com/"))
        return

    bundle = load_site_bundle(settings.config_path, overlay)
    if args.command == "reply-hr":
        # Черновик ответа рекрутёру: текст HR приходит в stdin, готовый ответ — в stdout
        # (его виджет кладёт в буфер обмена). Логи идут в stderr, stdout остаётся чистым.
        from .orchestrator import reply_to_hr
        hr_text = sys.stdin.read().strip()
        if not hr_text:
            print("пустой ввод: нет текста HR в stdin", file=sys.stderr)
            raise SystemExit(2)
        print(reply_to_hr(settings, bundle, hr_text))
        return
    if args.command == "chats":
        store = Store(settings.db_path)
        try:
            pending = store.pending_notify_chats()
            if args.profile:
                pending = [p for p in pending if p.profile == args.profile]
            if args.json:
                import json as _json
                print(_json.dumps(
                    [
                        {"profile": p.profile, "chat_id": p.chat_id,
                         "employer": p.employer, "title": p.title}
                        for p in pending
                    ],
                    ensure_ascii=False,
                ))
                return
            from .tasks.chat_open import open_pending_chats
            asyncio.run(_run_signalled(
                open_pending_chats(settings, store, args.profile)
            ))
        finally:
            store.close()
        return
    if args.command == "fill-form":
        if not args.url:
            print("нужен --url со ссылкой на форму", file=sys.stderr)
            raise SystemExit(2)
        from .orchestrator import run_fill_form
        asyncio.run(run_fill_form(settings, bundle, args.url, submit=not args.no_submit))
        return
    if args.command == "once":
        from .orchestrator import run_once
        asyncio.run(run_once(settings, bundle))
    elif args.command == "cleanup":
        from .orchestrator import run_cleanup
        asyncio.run(run_cleanup(settings, bundle, dry_run=args.dry))
    elif args.command == "summary":
        import json as _json
        store = Store(settings.db_path)
        try:
            payload = store.summary_payload(
                settings.profile_name,
                args.since,
                [g.name for g in bundle.site.groups()],
                bundle.listings_filter.daily_limit,
            )
        finally:
            store.close()
        print(_json.dumps(payload, ensure_ascii=False))
        return
    else:  # run — ровно одна фаза (одно окно), запускается вручную
        from .orchestrator import run_enrich, run_forever, run_judge, run_scan
        chosen = [p for p, on in (("chat", args.chat), ("apply", args.apply),
                                  ("scan", args.scan), ("enrich", args.enrich),
                                  ("judge", args.judge)) if on]
        if len(chosen) != 1:
            parser.error(
                "для run укажите ровно одну фазу: --chat, --apply, --scan, --enrich "
                "или --judge"
            )
        phase = chosen[0]
        if phase == "scan":
            # --group N — одна группа; без --group — все группы подряд.
            asyncio.run(_run_signalled(run_scan(settings, bundle, group_name=args.group)))
        elif phase == "enrich":
            asyncio.run(_run_signalled(run_enrich(settings, bundle)))
        elif phase == "judge":
            asyncio.run(_run_signalled(run_judge(settings, bundle, rejudge=args.rejudge)))
        else:
            asyncio.run(_run_signalled(
                run_forever(settings, bundle, phase=phase, chat_once=args.chat_once)
            ))


if __name__ == "__main__":
    main()
