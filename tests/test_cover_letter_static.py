"""Сопроводительное письмо — статичный шаблон профиля, а не генерация LLM.

Раньше на каждый отклик уходило два запроса к модели (черновик под вакансию +
ревьюер). Смысла в этом не было: работодателю уходит одно и то же приветствие,
а всё важное — в контактах и резюме. Теперь текст берётся из cover_letter
профиля, контакты дописываются под ним дословно, LLM в откликах не участвует.
"""
import asyncio

import pytest
from pydantic import ValidationError

from autopilot.config import SiteBundle
from autopilot.site.base import Listing
from autopilot.tasks.listings import ListingHunter

LETTER = "Здравствуйте!\n\nМеня зовут Максим."
CONTACTS = "Максим Грязнов\nTelegram: @dftpnd"


class _Guard:
    async def allow(self, kind, context, proposed):
        return True


class _Store:
    def __init__(self):
        self.letters = []

    def record_application(self, profile, vid, title, url, status, letter):
        self.letters.append(letter)

    def log_event(self, *a, **kw):
        pass


class _Adapter:
    def __init__(self):
        self.sent = None

    async def read_listing_details(self, listing):
        return "полное описание"

    async def open_response(self, listing):
        pass

    async def submit_response(self, listing, text, answer_question):
        self.sent = text


def _run(store=None):
    adapter = _Adapter()
    hunter = ListingHunter(
        adapter=adapter, store=store or _Store(), guard=_Guard(), flt=None,
        letter=LETTER, contacts=CONTACTS, answerer=None,
        embedder=None, profile="p", profile_text="резюме",
    )
    asyncio.run(hunter._handle_one(Listing(id="1", title="Вакансия", body="тело", url="u")))
    return adapter


def test_letter_is_template_plus_contacts():
    assert _run().sent == f"{LETTER}\n\n{CONTACTS}"


def test_hunter_needs_no_llm_at_all():
    """У ListingHunter больше нет ни brain, ни prompts — отклик обходится без LLM."""
    import inspect

    params = inspect.signature(ListingHunter.__init__).parameters
    assert "brain" not in params and "prompts" not in params


def test_stored_letter_matches_sent():
    store = _Store()
    assert store.letters == [] and _run(store=store).sent == store.letters[0]


BASE = {
    "site": {"name": "hh", "listings_url": "http://hh/search"},
    "listings_filter": {},
    "prompts": {"chat_system": "c"},
    "cover_letter": "Здравствуйте!",
}


def test_empty_cover_letter_rejected():
    """Пустой шаблон — это отклики с пустым письмом, ловим на загрузке конфига."""
    with pytest.raises(ValidationError, match="cover_letter"):
        SiteBundle.model_validate({**BASE, "cover_letter": "   "})


def test_cover_letter_ok():
    assert SiteBundle.model_validate(BASE).cover_letter == "Здравствуйте!"
