"""Форма отклика открывается ТОЛЬКО с готовым письмом на руках.

Переход на hh.ru/applicant/vacancy_response?vacancyId=… сам создаёт отклик —
пустой, без сопроводительного. Поэтому «уже откликались»/«прогноз отказа»
проверяются на странице вакансии (read_listing_details), письмо пишется до
формы, и open_response вызывается последним. Иначе каждая вакансия, на которой
мы разворачивались, уходила работодателю как отклик без письма.
"""
import asyncio

import pytest

from autopilot.site.base import AlreadyApplied, Listing
from autopilot.tasks.listings import ListingHunter


class _Brain:
    def __init__(self, order):
        self.calls = 0
        self._order = order

    def complete(self, system, user):
        self.calls += 1
        self._order.append("letter")
        return "письмо"


class _Reviewer:
    def refine(self, draft, title):
        return draft


class _Guard:
    def __init__(self, approve=True):
        self.approve = approve

    async def allow(self, kind, context, proposed):
        return self.approve


class _Prompts:
    listing_system = "s"


class _Store:
    def record_application(self, *a, **kw):
        pass

    def log_event(self, *a, **kw):
        pass


class _Adapter:
    def __init__(self, order, already=False):
        self.order = order
        self.already = already
        self.opened = False
        self.submitted = False

    async def read_listing_details(self, listing):
        if self.already:
            raise AlreadyApplied(listing.title)
        return "полное описание"

    async def open_response(self, listing):
        self.opened = True
        self.order.append("open")

    async def submit_response(self, listing, text, answer_question):
        self.submitted = True
        self.order.append("submit")


def _hunter(adapter, brain, guard=None, store=None):
    return ListingHunter(
        adapter=adapter, brain=brain, store=store, guard=guard or _Guard(),
        prompts=_Prompts(), flt=None, reviewer=_Reviewer(), answerer=None,
        embedder=None, profile="p", profile_text="резюме",
    )


def _listing():
    return Listing(id="1", title="Вакансия", body="тело", url="u")


def test_no_llm_and_no_form_when_already_applied():
    order = []
    adapter, brain = _Adapter(order, already=True), _Brain(order)
    with pytest.raises(AlreadyApplied):
        asyncio.run(_hunter(adapter, brain)._handle_one(_listing()))
    assert not adapter.opened, "форму отклика нельзя открывать: это и есть отклик"
    assert brain.calls == 0, "LLM не должен вызываться для уже отработанной"
    assert not adapter.submitted


def test_form_opens_only_after_letter_is_ready():
    order = []
    adapter, brain = _Adapter(order), _Brain(order)
    asyncio.run(_hunter(adapter, brain, store=_Store())._handle_one(_listing()))
    assert order == ["letter", "open", "submit"], (
        "письмо пишется до открытия формы: открытие формы уже создаёт отклик"
    )


def test_form_not_opened_when_guard_declines():
    order = []
    adapter, brain = _Adapter(order), _Brain(order)
    sent = asyncio.run(
        _hunter(adapter, brain, guard=_Guard(approve=False))._handle_one(_listing())
    )
    assert sent is False
    assert not adapter.opened, "dry-run/отклонение не должно создавать отклик"
