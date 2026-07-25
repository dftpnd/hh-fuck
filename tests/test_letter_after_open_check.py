"""Письмо генерируется ТОЛЬКО после проверки страницы отклика.

Порядок в _handle_one: открыть форму отклика (open_response — там детектится
«уже откликались»/«пригласили»/вопросы/лимит) и лишь затем тратить LLM на
сопроводительное. Иначе каждый повторный заход жжёт вызов LLM впустую.
"""
import asyncio

import pytest

from autopilot.site.base import AlreadyApplied, Listing
from autopilot.tasks.listings import ListingHunter


class _Brain:
    def __init__(self):
        self.calls = 0

    def complete(self, system, user):
        self.calls += 1
        return "письмо"


class _Adapter:
    def __init__(self):
        self.opened = False
        self.submitted = False

    async def read_listing_details(self, listing):
        return "полное описание"

    async def open_response(self, listing):
        self.opened = True
        raise AlreadyApplied(listing.title)

    async def submit_response(self, listing, text, answer_question):
        self.submitted = True


def _hunter(adapter, brain):
    return ListingHunter(
        adapter=adapter, brain=brain, store=None, guard=None, prompts=None,
        flt=None, reviewer=None, answerer=None, embedder=None,
        profile="p", profile_text="резюме",
    )


def test_no_llm_call_when_already_applied():
    adapter, brain = _Adapter(), _Brain()
    hunter = _hunter(adapter, brain)
    listing = Listing(id="1", title="Вакансия", body="тело", url="u")
    with pytest.raises(AlreadyApplied):
        asyncio.run(hunter._handle_one(listing))
    assert adapter.opened, "страница отклика открыта до генерации письма"
    assert brain.calls == 0, "LLM не должен вызываться для уже отработанной"
    assert not adapter.submitted
