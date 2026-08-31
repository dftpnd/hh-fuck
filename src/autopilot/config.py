"""Загрузка настроек: секреты/поведение из .env, конфиг сайта из YAML."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml
from pydantic import BaseModel, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _group_name_from_url(url: str) -> str:
    """Имя группы поиска из URL — берём запрос `text=` (роль), иначе сам URL."""
    try:
        text = parse_qs(urlparse(url).query).get("text", [""])[0]
    except ValueError:
        text = ""
    return text or url


class Settings(BaseSettings):
    """Секреты и переключатели поведения (из окружения / .env)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # LLM (DeepSeek Platform, OpenAI-совместимый API)
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = "EMPTY"
    llm_model: str = "deepseek-v4-flash"
    llm_max_tokens: int = 1024
    # thinking-хак (chat_template_kwargs) — только для vLLM/Qwen; для DeepSeek False.
    llm_disable_thinking: bool = False

    # сайт
    site_url: str = "https://example.com"

    # поведение
    dry_run: bool = True
    require_approval: bool = True

    # пути
    browser_profile_dir: Path = Path("./data/browser-profile")
    db_path: Path = Path("./data/autopilot.db")
    # Резюме для загрузки в анкеты (Google Forms с полем «прикрепить CV»).
    cv_path: Path = Path("./data/cv.pdf")
    # По умолчанию показываем окно браузера и замедляем действия, чтобы человек
    # видел, что делает бот. В Docker/без дисплея выставьте HEADLESS=true.
    headless: bool = False
    browser_slow_mo_ms: int = 150

    # путь к YAML-конфигу сайта
    config_path: Path = Path("./config/config.yaml")

    # Эмбеддинги (подбор вакансий под резюме профиля). Модель многоязычная, локальная.
    embed_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    # Устройство эмбеддингов: cpu (по умолчанию — не конкурировать с локальным LLM за
    # видеопамять) или cuda (если GPU свободен).
    embed_device: str = "cpu"
    # Порог релевантности отклика: вакансии с косинусом ниже — пропускаем (0 — не резать).
    min_similarity: float = 0.0
    # Порядок откликов: "relevance" — по косинусу к резюме (свежесть — тай-брейк);
    # "fresh" — сначала самые свежие по дате публикации из допустимых групп.
    apply_order: str = "relevance"
    # Имя активного профиля (аккаунт/резюме). Ставит _apply_profile из --profile.
    # Ключ дедупа/лимита/счётчиков откликов; БД вакансий при этом общая на все профили.
    profile_name: str = "fullstack"

    # Telegram-бот для уведомлений о позитивных исходах чата (общий на все профили).
    # Пустой токен → уведомления выключены. Адресат (chat_id) — per-profile в YAML.
    telegram_bot_token: str = ""

    # Капчу решает ЖИВОЙ оператор в браузере, а не персона профиля, поэтому её
    # предупреждение всегда шлём сюда (dftpnd / профиль fullstack), независимо от
    # того, на каком профиле капча всплыла. Пусто → откат на per-profile chat_id.
    captcha_chat_id: str = "505943801"


class Selectors(BaseModel):
    chat_thread: str
    chat_message: str
    chat_message_author: str
    chat_message_text: str
    chat_input: str
    chat_send_button: str
    listing_card: str
    listing_title: str
    listing_body: str
    listing_link: str
    listing_respond_button: str
    listing_response_input: str
    listing_response_submit: str


class SearchGroup(BaseModel):
    """Именованный поиск (роль): имя для виджета/очереди + URL выдачи."""

    name: str
    url: str


class SiteConfig(BaseModel):
    name: str
    chat_poll_seconds: int = 30      # пауза между проходами в фазе чата
    listings_poll_seconds: int = 300  # пауза между проходами в фазе откликов
    # Именованные поиски (группы-роли): скан наполняет очередь по каждой отдельно,
    # виджет показывает кнопку и число новых вакансий на группу. В YAML можно писать
    # как объекты `{name, url}`, так и голые строки-URL (имя выведется из `text=`).
    # Пусто — используется единственный listings_url (обратная совместимость).
    listings_urls: list[SearchGroup] = []

    @field_validator("listings_urls", mode="before")
    @classmethod
    def _coerce_groups(cls, v):
        """Голую строку-URL превращаем в группу с именем из `text=`."""
        if not isinstance(v, list):
            return v
        return [
            {"name": _group_name_from_url(item), "url": item} if isinstance(item, str) else item
            for item in v
        ]
    # Стартовая очистка (полный скролл списка, выход из отказов/старше месяца).
    # По умолчанию ВЫКЛ — при старте бот смотрит только последние 2 дня (обычный проход).
    # Разовую полную очистку можно запустить командой `autopilot cleanup`.
    chat_cleanup_on_start: bool = False
    # chat_url и selectors нужны обобщённому ExampleSiteAdapter. Выделенные
    # адаптеры (например hh) хардкодят свои data-qa и не отвечают в чате,
    # поэтому оба поля опциональны.
    chat_url: str = ""
    listings_url: str
    # Сколько страниц выдачи собирать за проход (hh отдаёт ~20 вакансий/стр.).
    max_pages: int = 3
    # Потолок страниц для РАЗОВОГО скана группы: скан идёт до конца выдачи (пустая
    # страница/только дубли останавливают раньше), это лишь предохранитель от бесконечности.
    scan_max_pages: int = 50
    selectors: Selectors | None = None

    def groups(self) -> list[SearchGroup]:
        """Именованные группы поиска. Пусто — единственный listings_url как одна группа."""
        if self.listings_urls:
            return self.listings_urls
        return [SearchGroup(name=_group_name_from_url(self.listings_url), url=self.listings_url)]


class ListingsFilter(BaseModel):
    include_keywords: list[str] = []
    exclude_keywords: list[str] = []
    # Порог балла LLM-судьи заголовка (0-10): вакансии ниже — не откликаемся, как и
    # те, у кого вердикта ещё нет (fail-closed, см. ListingHunter._drop_by_title_fit).
    # 0 — фильтр выключен: профиль без target_role работает по-старому.
    title_min_fit: int = 0
    max_per_run: int = 5
    # Не откликаться больше N раз за сутки (анти-спам, человекоподобие).
    daily_limit: int = 30
    # Человеческая пауза между вакансиями — случайная в этом диапазоне (секунды).
    pace_min_seconds: float = 20
    pace_max_seconds: float = 90
    # Обогащение пула (enrich): сколько вакансий открыть за один проход и короткая
    # человеческая пауза между открытиями (только читаем, не откликаемся — пауза меньше).
    enrich_max_per_run: int = 40
    enrich_pace_min_seconds: float = 3
    enrich_pace_max_seconds: float = 8


class Prompts(BaseModel):
    chat_system: str
    # Ответы на вопросы работодателя: генерация ответа и его ужимание ревьюером.
    question_answer: str = ""
    question_review: str = ""
    # Ответ рекрутёру (кнопка «Ответить HR» в виджете). Пусто -> используется chat_system.
    hr_reply: str = ""
    # Судья заголовка вакансии (балл 0-10 к target_role профиля, см. tasks.title_fit).
    # Пусто -> судья не собирается, вердиктов нет.
    title_fit: str = ""


class SiteBundle(BaseModel):
    """Полный YAML-конфиг сайта."""

    # Контактный блок, который дописывается в конец письма ДОСЛОВНО (в коде,
    # чтобы LLM не переврала телефон/почту). Пусто -> ничего не добавляем.
    contacts: str = ""
    # Готовое сопроводительное письмо профиля — СТАТИЧНЫЙ текст приветствия, без
    # LLM и без подстановок. Работодателю уходит он + блок contacts под ним. Своё
    # у каждого профиля (в оверлее): подача у бэкенда и фуллстака разная.
    cover_letter: str = ""
    # Факты о себе для заполнения анкет/гугл-форм (имя, контакты, стек, опыт и т.п.).
    # Держим в конфиге (не в коде), чтобы личные данные не попадали в репозиторий.
    form_facts: str = ""
    # Единый текст профиля соискателя (резюме для LLM). Один источник правды:
    # подставляется вместо плейсхолдера {profile} во все промпты при загрузке
    # (см. _inline_profile). Правишь здесь — обновляется везде.
    profile: str = ""
    # Telegram chat_id адресата уведомлений (СВОЙ у каждого профиля; в оверлее).
    # Пусто → уведомления для профиля выключены.
    telegram_chat_id: str = ""
    # Ссылка на анкету (резюме) ЭТОГО профиля на hh — уходит в TG-пинг для быстрого
    # доступа. Пусто → строку в уведомлении опускаем.
    resume_url: str = ""
    # Целевая роль профиля в 2-4 строках: какие ЗАГОЛОВКИ вакансий берём, какие нет,
    # какой грейд. Это критерий LLM-судьи заголовка (tasks.title_fit) — намеренно НЕ
    # резюме: резюме перечисляет весь когда-либо тронутый стек и оправдывает что
    # угодно (именно из-за Go-абзаца в нём фулстак откликался на «Senior Go
    # разработчик»). Пусто -> судья выключен для профиля.
    target_role: str = ""
    # Allow-list групп поиска ЭТОГО профиля (имена из site.listings_urls). Пул общий на
    # все группы, но профиль откликается только на вакансии своих групп — иначе фулстак
    # ранжировал бы весь пул и брал чужое (Backend Go и т.п.). Пусто — все группы.
    groups: list[str] = []

    site: SiteConfig
    listings_filter: ListingsFilter
    prompts: Prompts

    @model_validator(mode="after")
    def _cover_letter_is_set(self) -> "SiteBundle":
        """Пустой шаблон = отклики с пустым письмом, а отклик не отозвать.

        Письмо больше не генерируется, брать его неоткуда, кроме cover_letter,
        поэтому пустое поле — ошибка конфига, а не тихая деградация в рантайме.
        """
        if not self.cover_letter.strip():
            raise ValueError(
                "cover_letter обязателен: это текст сопроводительного письма профиля "
                "(задайте его в config/profiles/<name>.yaml)"
            )
        return self

    @model_validator(mode="after")
    def _judge_is_complete(self) -> "SiteBundle":
        """Порог судьи без судьи — тихая смерть профиля, ловим здесь.

        title_min_fit > 0 не пропускает вакансии без вердикта (fail-closed), а
        вердикты выносит судья, которого не собрать без target_role профиля и
        промпта prompts.title_fit. Профиль с такой парой настроек не откликнется
        ни разу, и понять это по логу прохода трудно.
        """
        if self.listings_filter.title_min_fit <= 0:
            return self
        if not self.target_role.strip():
            raise ValueError(
                "listings_filter.title_min_fit > 0 требует target_role профиля — "
                "иначе вердиктов не будет и профиль перестанет откликаться совсем"
            )
        if not self.prompts.title_fit.strip():
            raise ValueError(
                "listings_filter.title_min_fit > 0 требует prompts.title_fit "
                "(промпт судьи заголовка) — иначе вердиктов не будет"
            )
        return self


def load_site_bundle(path: Path, overlay: Path | None = None) -> SiteBundle:
    if not path.exists():
        raise FileNotFoundError(
            f"Не найден {path}. Скопируйте config/config.example.yaml -> {path} и заполните селекторы."
        )
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    # Оверлей профиля соискателя: накладывает личные поля (резюме, контакты, поиски)
    # поверх базового конфига (промпты/фильтр/селекторы — общие). Нет файла — базовый как есть.
    if overlay is not None and overlay.exists():
        over = yaml.safe_load(overlay.read_text(encoding="utf-8")) or {}
        data = _deep_merge(data, over)
    bundle = SiteBundle.model_validate(data)
    return _inline_profile(bundle)


def _deep_merge(base: dict, over: dict) -> dict:
    """Рекурсивно наложить `over` на `base`. Словари сливаются по ключам, всё
    остальное (списки, скаляры) заменяется значением из `over` целиком."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _inline_profile(bundle: SiteBundle) -> SiteBundle:
    """Подставляет единый текст профиля вместо плейсхолдера {profile} в промптах.

    Так резюме соискателя хранится в одном поле (profile), а не дублируется в
    каждом промпте. Если profile пуст — плейсхолдеры оставляем как есть.
    """
    profile = bundle.profile.strip()
    if not profile:
        return bundle
    prompts = bundle.prompts
    for field in type(prompts).model_fields:
        value = getattr(prompts, field)
        if isinstance(value, str) and "{profile}" in value:
            setattr(prompts, field, value.replace("{profile}", profile))
    return bundle


DEFAULT_PROFILE = "fullstack"


def profile_browser_dir(settings: Settings, profile: str | None) -> Path:
    """Папка persistent-профиля Chromium под аккаунт: базовый профиль живёт в
    settings.browser_profile_dir, остальные — в data/profiles/<name>/browser-profile."""
    if not profile or profile == DEFAULT_PROFILE:
        return settings.browser_profile_dir
    return settings.db_path.parent / "profiles" / profile / "browser-profile"
