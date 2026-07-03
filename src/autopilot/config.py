"""Загрузка настроек: секреты/поведение из .env, конфиг сайта из YAML."""
from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Секреты и переключатели поведения (из окружения / .env)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # LLM
    llm_base_url: str = "http://192.168.1.116:30800/v1"
    llm_api_key: str = "EMPTY"
    llm_model: str = "qwen3-14b"
    llm_max_tokens: int = 1024
    llm_disable_thinking: bool = True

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
    browser_slow_mo_ms: int = 800

    # путь к YAML-конфигу сайта
    config_path: Path = Path("./config/config.yaml")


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


class SiteConfig(BaseModel):
    name: str
    chat_poll_seconds: int = 30
    listings_poll_seconds: int = 300
    # Цикл: чат (обработать всё) → отклики в течение этого окна → снова чат.
    listings_window_seconds: int = 1800  # ~30 мин на отклики между обходами чата
    # Несколько поисков (разные роли): бот проходит по всем, собирает и дедуплицирует.
    # Если пусто — используется единственный listings_url (обратная совместимость).
    listings_urls: list[str] = []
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
    selectors: Selectors | None = None


class ListingsFilter(BaseModel):
    include_keywords: list[str] = []
    exclude_keywords: list[str] = []
    max_per_run: int = 5
    # Не откликаться больше N раз за сутки (анти-спам, человекоподобие).
    daily_limit: int = 30
    # Человеческая пауза между вакансиями — случайная в этом диапазоне (секунды).
    pace_min_seconds: float = 20
    pace_max_seconds: float = 90
    # Спрашивать ли у LLM, релевантна ли вакансия. Если False — откликаемся на
    # всё, что прошло фильтр поиска (URL) и ключевые слова.
    check_relevance: bool = True


class Prompts(BaseModel):
    chat_system: str
    listing_system: str
    listing_relevance: str
    # Промпт ревьюера письма (второй проход). Пусто -> ревью пропускается.
    letter_review: str = ""
    # Ответы на вопросы работодателя: генерация ответа и его ужимание ревьюером.
    question_answer: str = ""
    question_review: str = ""


class SiteBundle(BaseModel):
    """Полный YAML-конфиг сайта."""

    # Контактный блок, который дописывается в конец письма ДОСЛОВНО (в коде,
    # чтобы LLM не переврала телефон/почту). Пусто -> ничего не добавляем.
    contacts: str = ""
    # Факты о себе для заполнения анкет/гугл-форм (имя, контакты, стек, опыт и т.п.).
    # Держим в конфиге (не в коде), чтобы личные данные не попадали в репозиторий.
    form_facts: str = ""

    site: SiteConfig
    listings_filter: ListingsFilter
    prompts: Prompts


def load_site_bundle(path: Path) -> SiteBundle:
    if not path.exists():
        raise FileNotFoundError(
            f"Не найден {path}. Скопируйте config/config.example.yaml -> {path} и заполните селекторы."
        )
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return SiteBundle.model_validate(data)
