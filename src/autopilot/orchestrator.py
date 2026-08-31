"""Сборка компонентов и цикл проходов (чат → отклики → чат …)."""
from __future__ import annotations

import asyncio
import signal

from loguru import logger

from .answerer import QuestionAnswerer
from .browser import BrowserSession
from .config import Settings, SiteBundle
from .embed import Embedder
from .llm import LlmUnavailable, QwenBrain
from .notify import TelegramNotifier, notifications_enabled
from .pause import PauseGate
from .site import ADAPTERS
from .site.hh_fetch import BrowserFetcher
from .store import Store
from .tasks import ActionGuard, ChatResponder, ListingHunter, PoolEnricher
from .tasks.shortlist import Shortlist
from .tasks.title_fit import TitleJudge
from .tasks.notifier import OutcomeNotifier


def captcha_target(settings: Settings, bundle: SiteBundle) -> str:
    """chat_id для предупреждения о капче: всегда оператор (captcha_chat_id / dftpnd),
    а не персона профиля. Пусто → откат на per-profile chat_id профиля."""
    return settings.captcha_chat_id or bundle.telegram_chat_id


async def _build(
    session: BrowserSession,
    settings: Settings,
    bundle: SiteBundle,
    pause_gate: PauseGate | None = None,
):
    page = await session.page()
    try:
        adapter_cls = ADAPTERS[bundle.site.name]
    except KeyError:
        raise ValueError(
            f"Неизвестный site.name='{bundle.site.name}'. Доступны: {', '.join(ADAPTERS)}"
        )
    transport = TelegramNotifier(settings.telegram_bot_token, bundle.telegram_chat_id)
    data_dir = settings.db_path.parent
    captcha_tx = TelegramNotifier(
        settings.telegram_bot_token,
        captcha_target(settings, bundle),
    )

    async def ping_captcha() -> None:
        store.log_event(settings.profile_name, "captcha")
        if captcha_tx.enabled and notifications_enabled(data_dir):
            await captcha_tx.send(
                f"🔒 [{settings.profile_name}] hh: капча в откликах. "
                "Реши её в открытом браузере — жду тебя."
            )

    adapter = adapter_cls(page, bundle.site, on_captcha=ping_captcha)
    brain = QwenBrain(settings)
    store = Store(settings.db_path)
    guard = ActionGuard(settings.dry_run, settings.require_approval)

    answerer = QuestionAnswerer(
        brain, bundle.prompts.question_answer, bundle.prompts.question_review
    )

    notifier = OutcomeNotifier(
        transport,
        store,
        settings.profile_name,
        data_dir=settings.db_path.parent,
        resume_url=bundle.resume_url,
    )

    # form_submit: реально отправлять заполненную форму только вне dry-run.
    chat = ChatResponder(
        adapter, brain, store, guard, bundle.prompts,
        form_submit=not settings.dry_run, cv_path=settings.cv_path,
        form_facts=bundle.form_facts, pause_gate=pause_gate, notifier=notifier,
        profile=settings.profile_name, shot_dir=data_dir / "forms",
    )
    # Группы откликов профиля: явный allow-list из оверлея (bundle.groups), а без него —
    # собственные поиски профиля (site.listings_urls). Ранжирование не берёт из пула
    # строки чужих групп, даже если они там остались от старых сканов.
    known = {g.name for g in bundle.site.groups()}
    unknown = [g for g in bundle.groups if g not in known]
    if unknown:
        logger.warning(
            "Профиль '{}': группы не найдены в конфиге и будут проигнорированы: {}. "
            "Доступны: {}",
            settings.profile_name, ", ".join(unknown), ", ".join(sorted(known)),
        )
    apply_groups = bundle.groups or [g.name for g in bundle.site.groups()]
    listings = ListingHunter(
        adapter, store, guard, bundle.listings_filter,
        bundle.cover_letter, bundle.contacts, answerer,
        embedder=Embedder(settings.embed_model, settings.embed_device),
        profile=settings.profile_name,
        profile_text=bundle.profile,
        min_similarity=settings.min_similarity,
        apply_order=settings.apply_order,
        groups=apply_groups,
        pause_gate=pause_gate,
    )
    return chat, listings, store


def _title_judge(brain: QwenBrain, bundle: SiteBundle) -> TitleJudge | None:
    """Судья заголовка профиля или None, если судить не по чему.

    Нужны обе половины: промпт судьи (общий, в base config) и target_role профиля
    (в оверлее). Нет target_role — профиль работает по-старому, и порог
    title_min_fit у него должен быть 0, иначе пул встанет весь неосуждённым.
    """
    if not bundle.prompts.title_fit or not bundle.target_role:
        logger.info(
            "Судья заголовка выключен (нет prompts.title_fit или target_role профиля)."
        )
        return None
    return TitleJudge(brain, bundle.prompts.title_fit, bundle.target_role)


def _shortlist(settings: Settings, bundle: SiteBundle, store: Store) -> Shortlist:
    """Кандидаты профиля на отклик — тот же отбор, что и в фазе откликов."""
    return Shortlist(
        store,
        Embedder(settings.embed_model, settings.embed_device),
        settings.profile_name,
        bundle.profile,
        groups=bundle.groups or [g.name for g in bundle.site.groups()],
        min_similarity=settings.min_similarity,
    )


async def run_once(settings: Settings, bundle: SiteBundle) -> None:
    """Один проход: чат + объявления. Удобно для отладки."""
    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        chat, listings, store = await _build(session, settings, bundle)
        try:
            if bundle.site.chat_cleanup_on_start:
                await _safe(chat.cleanup_stale)()
            await chat.run_once()
            await listings.run_once()
        finally:
            store.close()


async def run_cleanup(settings: Settings, bundle: SiteBundle, dry_run: bool = False) -> None:
    """Разовая очистка списка диалогов: выйти из отказов и чатов старше 2 недель.

    dry_run=True — только показать список кандидатов, ничего не закрывая.
    """
    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        chat, _listings, store = await _build(session, settings, bundle)
        try:
            await chat.cleanup_stale(dry_run=dry_run)
        finally:
            store.close()


# Короткая пауза между проходами откликов, когда прошлый дал новые отклики (не долбим подряд).
_LISTINGS_GAP_S = 1


def _human_gap(seconds: int) -> str:
    """Пауза словами для лога/виджета: 1800 -> «30м», 95 -> «1м35с», 40 -> «40с»."""
    if seconds < 60:
        return f"{seconds}с"
    m, s = divmod(int(seconds), 60)
    return f"{m}м" if s == 0 else f"{m}м{s:02d}с"


def _install_pause_gate() -> PauseGate:
    """Мягкая пауза: SIGUSR1 — встать, SIGUSR2 — продолжить (шлёт виджет).

    Флаг проверяется на границах шагов внутри проходов (wait_if_paused) и между ними.
    """
    gate = PauseGate()
    loop = asyncio.get_running_loop()
    for sig, action in ((signal.SIGUSR1, gate.pause), (signal.SIGUSR2, gate.resume)):
        try:
            loop.add_signal_handler(sig, action)
        except NotImplementedError:  # не-Unix — мягкой паузы не будет
            logger.warning("Сигналы паузы недоступны на этой платформе")
    return gate


async def run_scan(
    settings: Settings, bundle: SiteBundle, *, group_name: str | None = None
) -> None:
    """Разовый скан: одной группы (group_name) или ВСЕХ по очереди (None), затем выход.

    Один проход по всей пагинации каждой цели в ОДНОМ окне (профиль браузера занят —
    группы сканируются последовательно). По завершении процесс выходит сам (кнопка
    скана в виджете гаснет — «сканер дошёл до конца»); повторное нажатие в виджете
    шлёт SIGTERM и обрывает скан досрочно. scan.json обновляем после каждой группы,
    чтобы счётчики в виджете росли по ходу.
    """
    all_groups = bundle.site.groups()
    all_names = [g.name for g in all_groups]
    if group_name is None:
        targets = all_groups  # все группы подряд
    else:
        by_name = {g.name: g for g in all_groups}
        if group_name not in by_name:
            raise ValueError(
                f"Неизвестная группа {group_name!r}. Доступны: {', '.join(all_names) or '—'}"
            )
        targets = [by_name[group_name]]

    gate = _install_pause_gate()
    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        _chat, listings, store = await _build(session, settings, bundle, pause_gate=gate)
        try:
            marked = False
            for group in targets:
                await gate.wait_if_paused()  # не начинать группу, стоя на паузе
                logger.info("Скан группы «{}» запущен.", group.name)
                await listings.scan_group(group)
                # Отметка — ОДНА на прогон, а не на группу: суточный бюджет сканов
                # (SCANS_PER_DAY в виджете) считает прогоны, и профиль на четыре
                # группы иначе выжигал его за полторы минуты одним проходом. Ставим
                # после первой же группы, чтобы оборванный скан тоже был засчитан.
                if not marked:
                    store.mark_scan_run(settings.profile_name)
                    marked = True
        finally:
            store.close()


async def run_enrich(settings: Settings, bundle: SiteBundle) -> None:
    """Обогащение пула через браузер: открываем каждую необогащённую вакансию в
    persistent-сессии (той же, что scan/apply — проходит DDoS-Guard hh), добираем
    полное описание + дату публикации + вектор от полного текста, затем выход.

    Браузер нужен, потому что страница вакансии hh теперь за DDoS-Guard и голым GET
    отдаёт 403 (см. site.hh_fetch.BrowserFetcher). Профиль браузера при обогащении
    занят — параллельно сканить/логиниться в том же профиле нельзя. Идёт пачками по
    enrich_max_per_run с человеческой паузой между запросами (см. PoolEnricher._pace),
    пока необогащённые не закончатся. Мягкая пауза (SIGUSR1/2) и досрочная остановка
    (SIGTERM — повторное нажатие кнопки в виджете) работают как обычно. scan.json
    обновляем после каждой пачки — остаток необогащённых в виджете убывает по ходу.
    """
    gate = _install_pause_gate()
    store = Store(settings.db_path)
    notifier = TelegramNotifier(
        settings.telegram_bot_token,
        captcha_target(settings, bundle),
    )
    notify_on = notifications_enabled(settings.db_path.parent)

    async def _ping_captcha() -> None:
        store.log_event(settings.profile_name, "captcha")
        if notify_on and notifier.enabled:
            await notifier.send(
                f"🔒 [{settings.profile_name}] hh-обогащение: капча. "
                "Реши её в открытом браузере — жду тебя."
            )

    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        enricher = PoolEnricher(
            store,
            Embedder(settings.embed_model, settings.embed_device),
            bundle.listings_filter,
            settings.profile_name,
            fetcher=BrowserFetcher(session.context, on_captcha=_ping_captcha),
            pause_gate=gate,
        )
        try:
            while store.unenriched_count(settings.profile_name) > 0:
                await gate.wait_if_paused()  # не начинать пачку, стоя на паузе
                before = store.unenriched_count(settings.profile_name)
                await enricher.enrich_pool()
                # Очередь не убыла (ни обогащено, ни помечено снятым) — реальный ступор
                # (блок/сеть), а не мёртвые вакансии. Стоп, чтобы не крутить вхолостую.
                if store.unenriched_count(settings.profile_name) >= before:
                    logger.warning(
                        "Обогащение: очередь не сдвинулась при {} необогащённых — "
                        "похоже на блокировку/сеть, останавливаюсь досрочно.",
                        store.unenriched_count(settings.profile_name),
                    )
                    break
        finally:
            store.close()


async def run_judge(settings: Settings, bundle: SiteBundle, rejudge: bool = False) -> None:
    """Оценка заголовков LLM-судьёй: браузер не нужен, только БД и модель.

    Судим ШОРТЛИСТ — тех, кто может дойти до отклика (группы профиля,
    обогащённость, порог косинуса). Судить весь пул было бы вчетверо-двадцатеро
    дороже: у фулстака 18.08 шортлист — 11 вакансий против 282 обогащённых.

    Гонять эту фазу нужно после скана и обогащения (у необогащённых вектор от
    карточки, шортлист по ним врёт) и после правки target_role — тогда с
    rejudge=True, чтобы сбросить обесценившиеся баллы.
    """
    gate = _install_pause_gate()
    store = Store(settings.db_path)
    try:
        if rejudge:
            cleared = store.clear_title_fits(settings.profile_name)
            logger.info("Сброшено баллов заголовка: {} — оцениваю заново.", cleared)
        await _judge_shortlist(settings, bundle, store, gate)
    finally:
        store.close()


async def _judge_shortlist(
    settings: Settings, bundle: SiteBundle, store: Store, gate: PauseGate
) -> int:
    """Судить шортлист профиля до последнего вердикта. Возвращает число новых.

    Общее тело для фазы `run --judge` и старта фазы откликов: без вердикта
    отклика не будет (_drop_by_title_fit fail-closed), поэтому судейство обязано
    случиться раньше первого прохода, а не отдельной кнопкой.
    """
    enricher = PoolEnricher(
        store,
        Embedder(settings.embed_model, settings.embed_device),
        bundle.listings_filter,
        settings.profile_name,
        fetcher=None,  # судейству браузер не нужен
        judge=_title_judge(QwenBrain(settings), bundle),
        shortlist=_shortlist(settings, bundle, store),
        pause_gate=gate,
    )
    total = 0
    while True:
        await gate.wait_if_paused()
        done = await enricher.judge_titles()
        if done == 0:
            break
        total += done
    logger.info(
        "Судейство завершено: {} новых вердиктов. Без вердикта в шортлисте: {}",
        total, len(_shortlist(settings, bundle, store).unjudged()),
    )
    return total


async def run_fill_form(settings: Settings, bundle: SiteBundle, url: str, submit: bool) -> None:
    """Разовый прогон агента по форме — для отладки на живых сайтах без ожидания письма.

    Ответы на поля идут через тот же FieldAnswerer, что и боевой чат-пайплайн
    (FormHandler), чтобы живая проверка отражала то, что реально уйдёт работодателю."""
    from .site.webform import fill_web_form
    from .tasks.chat_forms import FieldAnswerer

    brain = QwenBrain(settings)
    answer = FieldAnswerer(brain, bundle.prompts, bundle.form_facts or "")

    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        res = await fill_web_form(
            session.context, url, answer, submit, settings.cv_path, brain=brain,
            shot_dir=settings.db_path.parent / "forms", tag="cli",
        )
    logger.info("Результат: {}", res)


def reply_to_hr(settings: Settings, bundle: SiteBundle, hr_text: str) -> str:
    """Черновик ответа рекрутёру: LLM (DeepSeek) отвечает от лица профиля на присланный
    текст HR. Системный промпт — hr_reply (человеческий тон, подстройка под рекрутёра);
    если он пуст, откат на chat_system. Без браузера. Возвращает текст ответа (виджет
    кладёт его в буфер обмена)."""
    brain = QwenBrain(settings)
    system = bundle.prompts.hr_reply.strip() or bundle.prompts.chat_system
    return brain.complete(system, hr_text.strip())


async def _preflight_llm(settings: Settings, bundle: SiteBundle) -> None:
    brain = QwenBrain(settings)
    try:
        await asyncio.to_thread(brain.ping)
    except LlmUnavailable as exc:
        logger.error(
            "🧠 LLM не отвечает корректно (base_url={}, model={}): {}. "
            "Автопилот не стартует — проверь LLM_MODEL/LLM_API_KEY в .env.",
            settings.llm_base_url, settings.llm_model, exc,
        )
        transport = TelegramNotifier(settings.telegram_bot_token, bundle.telegram_chat_id)
        if transport.enabled and notifications_enabled(settings.db_path.parent):
            await transport.send(
                f"🧠 [{settings.profile_name}] автопилот не стартовал: LLM недоступна.\n"
                f"model={settings.llm_model}\n{exc}"
            )
        raise SystemExit(1) from exc


async def run_forever(
    settings: Settings, bundle: SiteBundle, *, phase: str, chat_once: bool = False
) -> None:
    """Постоянная работа автопилота в ОДНОЙ фазе (одно окно браузера).

    Фазы запускаются по отдельности вручную (кнопками виджета), одновременно не бывают:
      * phase="chat"  — крутим только чат: обработать всех ждущих, пауза, повтор;
        с chat_once=True — ровно один проход и выход, без паузы до следующего
        (виджет так гоняет чат, пока дневной лимит откликов не выбран);
      * phase="apply" — крутим только отклики: проход выдачи, пауза (короче, если были
        новые отклики; длиннее — если пусто/лимит), повтор.

    Совмещённый режим (чат ↔ отклики в двух окнах) убран: один браузер-профиль → один
    процесс, одно окно.
    """
    if phase not in ("chat", "apply"):
        raise ValueError(f"Неизвестная фаза {phase!r}: ожидается 'chat' или 'apply'")

    await _preflight_llm(settings, bundle)

    gate = _install_pause_gate()

    async with BrowserSession(
        settings.browser_profile_dir, settings.headless, settings.browser_slow_mo_ms
    ) as session:
        chat, listings, store = await _build(session, settings, bundle, pause_gate=gate)
        try:
            if phase == "chat":
                if bundle.site.chat_cleanup_on_start:
                    await _safe(chat.cleanup_stale)()
                logger.info("Автопилот запущен: только чат. dry_run={}", settings.dry_run)
                while True:
                    await gate.wait_if_paused()  # не начинать проход, стоя на паузе
                    acted = None
                    try:
                        acted = await chat.run_once()
                    except Exception:  # noqa: BLE001 — проход не должен ронять процесс
                        logger.exception("Ошибка в проходе чата — продолжаю")
                    if acted == 0:
                        # Целый проход без единого ответа — чат разобран. Выходим:
                        # виджет увидит завершение процесса и поведёт ход дальше.
                        logger.info("Чат разобран — отвечать нечего, завершаю фазу чата.")
                        return
                    if chat_once:
                        logger.info(
                            "Проход чата закончен (обработано {}) — режим одного прохода, "
                            "завершаю фазу чата.", acted,
                        )
                        return
                    gap = bundle.site.chat_poll_seconds
                    logger.info(
                        "😴 Проход чата закончен (обработано {}). Сплю {} до следующего.",
                        acted, _human_gap(gap),
                    )
                    await asyncio.sleep(gap)
            else:  # apply
                logger.info(
                    "Автопилот запущен: отклики из очереди скана. dry_run={}",
                    settings.dry_run,
                )
                try:
                    await _judge_shortlist(settings, bundle, store, gate)
                except Exception:  # noqa: BLE001 — судейство не должно ронять фазу
                    logger.exception(
                        "Ошибка судейства заголовков — иду откликаться на уже осуждённых"
                    )
                try:
                    await listings.bump_resumes()
                except Exception:  # noqa: BLE001 — подъём резюме не должен ронять фазу
                    logger.exception("Не смог поднять резюме в поиске — продолжаю")
                while True:
                    await gate.wait_if_paused()  # не начинать проход, стоя на паузе
                    handled = 0
                    try:
                        handled = await listings.apply_from_queue()
                    except Exception:  # noqa: BLE001 — проход не должен ронять процесс
                        logger.exception("Ошибка в проходе откликов — продолжаю")
                    if handled is None:
                        # Пул пуст — фазе нечего делать. Выходим: виджет увидит
                        # завершение процесса и поведёт ход дальше (чат → ротация).
                        logger.info("Пул пуст — завершаю фазу откликов.")
                        return
                    gap = _LISTINGS_GAP_S if handled else bundle.site.listings_poll_seconds
                    if gap > _LISTINGS_GAP_S:
                        logger.info(
                            "😴 Новых откликов в проходе нет. Сплю {} до следующего.",
                            _human_gap(gap),
                        )
                    await asyncio.sleep(gap)
        finally:
            store.close()


def _safe(coro_fn):
    """Обёртка: ошибка в одном проходе не должна ронять весь процесс."""

    async def wrapper():
        try:
            await coro_fn()
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка в задаче — продолжаем")

    return wrapper
