"""Форма отклика открывается ПОСЛЕДНЕЙ — когда развернуться уже негде.

Переход на hh.ru/applicant/vacancy_response?vacancyId=… сам создаёт отклик —
пустой, без сопроводительного. Поэтому «уже откликались»/«прогноз отказа»
проверяются на странице вакансии (read_listing_details), там же спрашиваем
guard, и только потом вызывается open_response. Иначе каждая вакансия, на
которой мы разворачивались, уходила работодателю как отклик без письма.
"""
import asyncio

import pytest

from autopilot.site.base import AlreadyApplied, Listing
from autopilot.tasks.listings import ListingHunter


class _Guard:
    def __init__(self, approve=True):
        self.approve = approve

    async def allow(self, kind, context, proposed):
        return self.approve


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
        self.order.append("read")
        if self.already:
            raise AlreadyApplied(listing.title)
        return "полное описание"

    async def open_response(self, listing):
        self.opened = True
        self.order.append("open")

    async def submit_response(self, listing, text, answer_question):
        self.submitted = True
        self.order.append("submit")


def _hunter(adapter, guard=None, store=None):
    return ListingHunter(
        adapter=adapter, store=store, guard=guard or _Guard(), flt=None,
        letter="письмо", contacts="контакты", answerer=None,
        embedder=None, profile="p", profile_text="резюме",
    )


def _listing():
    return Listing(id="1", title="Вакансия", body="тело", url="u")


def test_no_form_when_already_applied():
    order = []
    adapter = _Adapter(order, already=True)
    with pytest.raises(AlreadyApplied):
        asyncio.run(_hunter(adapter)._handle_one(_listing()))
    assert not adapter.opened, "форму отклика нельзя открывать: это и есть отклик"
    assert not adapter.submitted


def test_form_opens_only_after_vacancy_page_checks():
    order = []
    adapter = _Adapter(order)
    asyncio.run(_hunter(adapter, store=_Store())._handle_one(_listing()))
    assert order == ["read", "open", "submit"], (
        "страница вакансии читается до открытия формы: открытие уже создаёт отклик"
    )


def test_form_not_opened_when_guard_declines():
    order = []
    adapter = _Adapter(order)
    sent = asyncio.run(
        _hunter(adapter, guard=_Guard(approve=False))._handle_one(_listing())
    )
    assert sent is False
    assert not adapter.opened, "dry-run/отклонение не должно создавать отклик"
