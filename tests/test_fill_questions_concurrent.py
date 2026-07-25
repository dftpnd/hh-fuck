"""_fill_questions отвечает на все вопросы, а LLM-вызовы идут ПАРАЛЛЕЛЬНО.

Раньше вопросы решались по очереди: N свободных вопросов = N последовательных
задержек LLM (каждый ещё с ревью). Теперь answer_question для всех вопросов
запускается конкурентно — на форме с несколькими вопросами это ~одна задержка
вместо N. Проверяем: все ответы применены и вызовы шли внахлёст.
"""
import asyncio
import time

from autopilot.site.base import Listing
from autopilot.site.hh_listings import HhListingsOps

TASK = "[data-qa='task-body']"
QUESTION = "[data-qa='task-question']"
OPTION = "label[data-qa='cell']"


class _Node:
    def __init__(self, text="", visible=True):
        self._text = text
        self._visible = visible
        self.filled = None
        self.clicked = False

    @property
    def first(self):
        return self

    async def count(self):
        return 1

    async def inner_text(self):
        return self._text

    async def is_visible(self):
        return self._visible

    async def fill(self, text):
        self.filled = text

    async def click(self):
        self.clicked = True


class _Options:
    def __init__(self, texts):
        self._nodes = [_Node(t) for t in texts]

    async def count(self):
        return len(self._nodes)

    def nth(self, i):
        return self._nodes[i]


class _Block:
    def __init__(self, question, options=None, textarea=True):
        self.q = _Node(question)
        self.options = _Options(options or [])
        self.textarea = _Node("", visible=textarea and not options)

    def locator(self, sel):
        if sel == QUESTION:
            return self.q
        if sel == OPTION:
            return self.options
        if sel == "textarea":
            return self.textarea
        return _Node("")


class _Blocks:
    def __init__(self, blocks):
        self._blocks = blocks

    async def count(self):
        return len(self._blocks)

    def nth(self, i):
        return self._blocks[i]


class _QuestionsPage:
    def __init__(self, blocks):
        self._blocks = _Blocks(blocks)

    def locator(self, sel):
        if sel == TASK:
            return self._blocks
        return _Node("")


def test_all_questions_answered_concurrently():
    blocks = [
        _Block("Сколько лет опыта?", textarea=True),
        _Block("Знаете SQL?", options=["Да", "Нет"]),
        _Block("Готовы к переезду?", textarea=True),
    ]
    page = _QuestionsPage(blocks)
    ops = HhListingsOps(page, None)

    overlap = {"active": 0, "max": 0}

    def answer_question(q, opts):
        overlap["active"] += 1
        overlap["max"] = max(overlap["max"], overlap["active"])
        time.sleep(0.15)
        overlap["active"] -= 1
        return "Да" if opts else "5 лет"

    listing = Listing(id="1", title="Аналитик", body="", url="u")
    asyncio.run(ops._fill_questions(listing, answer_question))

    assert blocks[0].textarea.filled == "5 лет"
    assert blocks[1].options._nodes[0].clicked, "выбран вариант «Да»"
    assert blocks[2].textarea.filled == "5 лет"
    assert overlap["max"] >= 2, "LLM-вызовы должны идти параллельно, а не по очереди"
