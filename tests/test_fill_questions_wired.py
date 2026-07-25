"""Бот проходит вопросы/тесты работодателя, а не пропускает вакансию.

Инфраструктура (_fill_questions + QuestionAnswerer) была, но не подключена:
open_response при task_block сразу кидал ResponseNeedsQuestions. Теперь наличие
вопросов НЕ пропускает вакансию — submit_response их заполняет, а решает штатный
submit-гейт (обязательный без ответа → кнопка не активна → ResponseNeedsQuestions).
"""
import asyncio

import pytest

from autopilot.site.base import Listing
from autopilot.site.hh_listings import HhListingsOps


def _listing():
    return Listing(id="1", title="Системный аналитик", body="", url="https://hh.ru/vacancy/1")


class _EnabledSubmit:
    @property
    def first(self):
        return self

    async def wait_for(self, **kwargs):
        pass

    async def is_enabled(self):
        return True

    async def click(self):
        _EnabledSubmit.clicked = True


class _SubmitPage:
    def locator(self, sel):
        return _EnabledSubmit()


def test_submit_response_fills_questions():
    _EnabledSubmit.clicked = False
    ops = HhListingsOps(_SubmitPage(), None)
    calls = {"letter": False, "questions": False}

    async def fake_letter(listing, text):
        calls["letter"] = True

    async def fake_questions(listing, answer_question):
        calls["questions"] = True

    ops._fill_letter_or_raise = fake_letter
    ops._fill_questions = fake_questions
    ops._click_if_present = lambda *a, **k: asyncio.sleep(0)

    asyncio.run(ops.submit_response(_listing(), "письмо", lambda q, o: "да"))
    assert calls["letter"] and calls["questions"], "письмо и вопросы должны заполниться"
    assert _EnabledSubmit.clicked, "отклик отправлен"


class _Loc:
    def __init__(self, n):
        self._n = n

    async def count(self):
        return self._n


class _FormWithQuestionsPage:
    url = "https://hh.ru/applicant/vacancy_response?vacancyId=1"

    async def goto(self, *a, **k):
        pass

    async def wait_for_timeout(self, ms):
        pass

    async def evaluate(self, script):
        return False

    def locator(self, sel):
        return _Loc(1 if "task" in sel or "response-letter-toggle" in sel else 0)


class _OpsQuestionsForm(HhListingsOps):
    def _response_unavailable(self):
        return False

    async def _daily_limit_reached(self):
        return False

    async def _likely_rejection(self):
        return False

    async def _page_says_responded(self):
        return False


def test_open_response_does_not_skip_on_questions():
    ops = _OpsQuestionsForm(_FormWithQuestionsPage(), None)
    asyncio.run(ops.open_response(_listing()))
