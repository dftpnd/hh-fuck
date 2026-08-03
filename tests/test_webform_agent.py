import asyncio

from autopilot.site.webform.agent import MAX_STEPS, FormAgent


class FakeBrain:
    def __init__(self, replies):
        self.replies = list(replies)
        self.asked = []

    def complete(self, system, user):
        self.asked.append(user)
        return self.replies.pop(0) if self.replies else '{"action":"done","ref":-1}'


class FakePage:
    """Снимок и журнал действий. Кнопка «Отправить» исчезает после клика."""

    def __init__(self):
        self.done_clicked = False
        self.acted = []

    async def snap(self):
        if self.done_clicked:
            return [{"ref": 0, "kind": "text", "label": "Спасибо, заявка принята",
                     "options": [], "required": False, "value": "", "origin": "https://ok.test"}]
        return [
            {"ref": 0, "kind": "text", "label": "Имя", "options": [], "required": True,
             "value": "", "origin": "https://ok.test"},
            {"ref": 1, "kind": "button", "label": "Отправить", "options": [], "required": False,
             "value": "", "origin": "https://ok.test"},
        ]

    async def act(self, action, elements):
        self.acted.append((action["action"], action["ref"]))
        if action["action"] == "click" and action["ref"] == 1:
            self.done_clicked = True


def _agent(brain, submit=True, **kw):
    return FormAgent(brain, submit=submit, origin="https://ok.test", **kw)


def test_fills_then_submits():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "submitted"
    assert res["filled"] == 1
    assert page.acted == [("fill", 0), ("click", 1)]


def test_no_submit_stops_before_click():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain, submit=False).run(page.snap, page.act))
    assert res["status"] == "filled"
    assert ("click", 1) not in page.acted


def test_step_limit_is_stuck():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":0}'] * (MAX_STEPS + 5))
    res = asyncio.run(_agent(brain, max_steps=3).run(page.snap, page.act))
    assert res["status"] == "stuck"
    assert "шаг" in res["reason"].lower()
    assert res["steps"] == 3


def test_garbage_json_retries_once_then_stuck():
    page = FakePage()
    brain = FakeBrain(["не знаю", "тоже не знаю"])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "stuck"
    assert len(brain.asked) == 2
    assert page.acted == []


def test_garbage_then_valid_continues():
    page = FakePage()
    brain = FakeBrain(["мусор", '{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "submitted"


def test_nonconsecutive_garbage_does_not_abort():
    page = FakePage()
    brain = FakeBrain(["мусор", '{"action":"fill","ref":0}', "снова мусор",
                       '{"action":"click","ref":1}', '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "submitted"


def test_rejected_action_is_not_executed():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":42}', '{"action":"fill","ref":0}',
                       '{"action":"click","ref":1}', '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert ("fill", 42) not in page.acted
    assert res["status"] == "submitted"


def test_submit_clicked_only_once():
    page = FakePage()
    brain = FakeBrain(['{"action":"click","ref":1}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    asyncio.run(_agent(brain).run(page.snap, page.act))
    assert page.acted.count(("click", 1)) == 1


def test_empty_page_is_stuck():
    brain = FakeBrain([])

    async def snap():
        return []

    async def act(action, elements):
        raise AssertionError("действий быть не должно")

    res = asyncio.run(_agent(brain).run(snap, act))
    assert res["status"] == "stuck"
    assert "полей" in res["reason"].lower() or "элемент" in res["reason"].lower()
