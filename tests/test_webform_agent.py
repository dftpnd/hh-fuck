import asyncio

from autopilot.site.webform.agent import MAX_STEPS, STEP_MAX_TOKENS, FormAgent


class FakeBrain:
    def __init__(self, replies):
        self.replies = list(replies)
        self.asked = []
        self.max_tokens_seen = []

    def complete(self, system, user, max_tokens=None):
        self.asked.append(user)
        self.max_tokens_seen.append(max_tokens)
        return self.replies.pop(0) if self.replies else '{"action":"done","ref":-1}'


class FakePage:
    """Снимок и журнал действий. Кнопка «Отправить» исчезает после клика,
    если vanishing=True; иначе страница остаётся прежней (так проверяется
    само правило «жмём отправку один раз», а не отсутствие кнопки)."""

    def __init__(self, vanishing=True):
        self.done_clicked = False
        self.vanishing = vanishing
        self.acted = []

    async def snap(self):
        if self.done_clicked and self.vanishing:
            return [{"ref": 0, "kind": "text", "label": "Спасибо, заявка принята",
                     "options": [], "required": False, "value": "", "href": "", "foreign": False}]
        return [
            {"ref": 0, "kind": "text", "label": "Имя", "options": [], "required": True,
             "value": "", "href": "", "foreign": False},
            {"ref": 1, "kind": "button", "label": "Отправить", "options": [], "required": False,
             "value": "", "href": "", "foreign": False},
        ]

    async def act(self, action, elements):
        self.acted.append((action["action"], action["ref"]))
        if action["action"] == "click" and action["ref"] == 1:
            self.done_clicked = True


def _agent(brain, submit=True, **kw):
    return FormAgent(brain, submit=submit, **kw)


def test_fills_then_submits():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "submitted"
    assert res["filled"] == 1
    assert page.acted == [("fill", 0), ("click", 1)]


def test_step_call_uses_agent_token_budget():
    """Reasoning-модель (deepseek-v4-flash) тратит сотни токенов на рассуждение
    до короткого JSON-ответа — глобального LLM_MAX_TOKENS на это не хватает
    (см. STEP_MAX_TOKENS в site/webform/agent.py). Без этой проверки регрессия
    (возврат к дефолтному бюджету) молча вернёт пустой content на реальной странице."""
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    asyncio.run(_agent(brain).run(page.snap, page.act))
    assert brain.max_tokens_seen
    assert all(tokens == STEP_MAX_TOKENS for tokens in brain.max_tokens_seen)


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
    """Кнопка отправки НЕ исчезает после клика — второй клик должен отбить само
    правило единственной отправки, а не отсутствие ref на странице."""
    page = FakePage(vanishing=False)
    brain = FakeBrain(['{"action":"click","ref":1}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert page.acted.count(("click", 1)) == 1
    assert res["status"] == "submitted"
    assert "уже отправлена" in brain.asked[-1].lower()


def test_empty_page_is_stuck():
    brain = FakeBrain([])

    async def snap():
        return []

    async def act(action, elements):
        raise AssertionError("действий быть не должно")

    res = asyncio.run(_agent(brain).run(snap, act))
    assert res["status"] == "stuck"
    assert "полей" in res["reason"].lower() or "элемент" in res["reason"].lower()


# --- сбой страницы не должен стирать факт отправки ---

class CrashingPage(FakePage):
    """Страница, которая после клика по отправке уезжает на «спасибо»: следующий
    снимок падает с «Execution context was destroyed» — как настоящий Playwright."""

    async def snap(self):
        if self.done_clicked:
            raise RuntimeError("Execution context was destroyed")
        return await FakePage.snap(self)


def test_crash_after_submit_reports_submitted_not_error():
    page = CrashingPage()
    brain = FakeBrain(['{"action":"fill","ref":0}', '{"action":"click","ref":1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "submitted"
    assert res["filled"] == 1


def test_crash_before_submit_is_stuck_with_reason():
    page = FakePage()

    async def snap():
        raise RuntimeError("Execution context was destroyed")

    brain = FakeBrain([])
    res = asyncio.run(_agent(brain).run(snap, page.act))
    assert res["status"] == "stuck"
    assert "Execution context was destroyed" in res["reason"]


def test_act_failure_does_not_propagate():
    page = FakePage()

    async def act(action, elements):
        raise RuntimeError("Timeout 30000ms exceeded")

    brain = FakeBrain(['{"action":"fill","ref":0}'])
    res = asyncio.run(_agent(brain).run(page.snap, act))
    assert res["status"] == "stuck"
    assert "Timeout" in res["reason"]


class DeadBrain:
    """LLM, которая отвечает N раз, а потом падает — как LlmUnavailable/сеть."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.asked = []

    def complete(self, system, user, max_tokens=None):
        self.asked.append(user)
        if not self.replies:
            raise RuntimeError("LlmUnavailable: 502 Bad Gateway")
        return self.replies.pop(0)


def test_llm_failure_after_submit_reports_submitted():
    """Шаг ПОСЛЕ клика по отправке: если бы падение LLM выпустилось наружу, чат ушёл
    бы в retry без пометки — и работодатель получил бы вторую анкету."""
    page = FakePage(vanishing=False)
    brain = DeadBrain(['{"action":"click","ref":1}'])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "submitted"
    assert page.acted.count(("click", 1)) == 1


def test_llm_failure_before_submit_is_stuck():
    page = FakePage()
    brain = DeadBrain([])
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "stuck"
    assert "LlmUnavailable" in res["reason"]
    assert page.acted == []


# --- «Откликнуться» на лендинге — вход в анкету, а не её отправка ---

def _btn(ref, label):
    return {"ref": ref, "kind": "button", "label": label, "options": [], "required": False,
            "value": "", "href": "", "foreign": False}


def _field(ref, label):
    return {"ref": ref, "kind": "text", "label": label, "options": [], "required": True,
            "value": "", "href": "", "foreign": False}


class LandingPage:
    """Страница вакансии: сначала одна кнопка «ОТКЛИКНУТЬСЯ», после клика — анкета."""

    def __init__(self):
        self.opened = False
        self.acted = []

    async def snap(self):
        if not self.opened:
            return [_btn(0, "ОТКЛИКНУТЬСЯ")]
        return [_field(0, "Имя и фамилия"), _btn(1, "ОТПРАВИТЬ ЗАЯВКУ")]

    async def act(self, action, elements):
        self.acted.append((action["action"], action["ref"]))
        if not self.opened and action["action"] == "click":
            self.opened = True


def test_apply_button_without_fields_opens_form_instead_of_ending_dry_run():
    page = LandingPage()
    brain = FakeBrain(['{"action":"click","ref":0}', '{"action":"fill","ref":0}',
                       '{"action":"click","ref":1}'])
    res = asyncio.run(_agent(brain, submit=False).run(page.snap, page.act))
    assert page.acted == [("click", 0), ("fill", 0)]
    assert res["filled"] == 1
    assert res["status"] == "filled"


def test_apply_button_next_to_fields_still_counts_as_submit():
    page = FakePage()
    brain = FakeBrain(['{"action":"fill","ref":0}', '{"action":"click","ref":1}',
                       '{"action":"done","ref":-1}'])
    page.snap = _snap_with_apply_label(page)
    res = asyncio.run(_agent(brain).run(page.snap, page.act))
    assert res["status"] == "submitted"


def _snap_with_apply_label(page):
    async def snap():
        if page.done_clicked and page.vanishing:
            return [_field(0, "Спасибо, заявка принята")]
        return [_field(0, "Имя"), _btn(1, "Откликнуться")]
    return snap
