"""Порог судьи заголовка без target_role — тихая смерть профиля, ловим на загрузке.

title_min_fit > 0 отсекает всё, у чего нет вердикта (fail-closed), а вердикты
выносит судья, которого без target_role не собрать. Профиль с такой парой
настроек молча перестаёт откликаться: пул полон, лимит не выбран, в логе одна
строка предупреждения. Поэтому это ошибка конфига, а не рантайма.
"""
import pytest
from pydantic import ValidationError

from autopilot.config import SiteBundle

BASE = {
    "cover_letter": "Здравствуйте!",
    "site": {"name": "hh", "listings_url": "http://hh/search"},
    "listings_filter": {},
    "prompts": {"chat_system": "c", "title_fit": "судья"},
}


def _bundle(**over):
    data = {**BASE, **over}
    data["listings_filter"] = {**BASE["listings_filter"], **over.get("listings_filter", {})}
    data["prompts"] = {**BASE["prompts"], **over.get("prompts", {})}
    return SiteBundle.model_validate(data)


def test_threshold_without_target_role_rejected():
    with pytest.raises(ValidationError, match="target_role"):
        _bundle(listings_filter={"title_min_fit": 6})


def test_threshold_without_judge_prompt_rejected():
    with pytest.raises(ValidationError, match="prompts.title_fit"):
        _bundle(listings_filter={"title_min_fit": 6}, target_role="фронтенд",
                prompts={"title_fit": ""})


def test_threshold_with_target_role_ok():
    assert _bundle(listings_filter={"title_min_fit": 6}, target_role="фронтенд").target_role


def test_zero_threshold_needs_nothing():
    """Фильтр выключен — судья не нужен, профиль работает по-старому."""
    assert _bundle().listings_filter.title_min_fit == 0


def test_target_role_without_threshold_ok():
    """Вердикты можно копить, не включая отсев — полезно, чтобы посмотреть баллы."""
    assert _bundle(target_role="фронтенд").listings_filter.title_min_fit == 0
