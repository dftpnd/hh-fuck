import asyncio

from autopilot.site.webform.actions import apply, match_option, parse_action, validate


def _els():
    return [
        {"ref": 0, "kind": "text", "label": "Имя", "options": [], "required": True,
         "value": "", "href": "", "foreign": False},
        {"ref": 1, "kind": "button", "label": "Отправить", "options": [], "required": False,
         "value": "", "href": "", "foreign": False},
        {"ref": 2, "kind": "button", "label": "Наш телеграм", "options": [], "required": False,
         "value": "", "href": "https://evil.test/tg", "foreign": True},
        {"ref": 3, "kind": "file", "label": "Резюме", "options": [], "required": True,
         "value": "", "href": "", "foreign": False},
    ]


def test_parse_plain_json():
    assert parse_action('{"action":"fill","ref":0}') == {"action": "fill", "ref": 0}


def test_parse_json_in_code_fence():
    raw = 'Вот действие:\n```json\n{"action":"click","ref":1}\n```'
    assert parse_action(raw) == {"action": "click", "ref": 1}


def test_parse_drops_unread_value_key():
    assert "value" not in parse_action('{"action":"fill","ref":0,"value":"Максим"}')


def test_parse_rejects_garbage():
    assert parse_action("я не знаю что делать") is None


def test_parse_rejects_unknown_action():
    assert parse_action('{"action":"navigate","ref":0}') is None


def test_validate_ok():
    assert validate({"action": "fill", "ref": 0}, _els()) == ""


def test_validate_rejects_missing_ref():
    assert validate({"action": "fill", "ref": 99}, _els()) != ""


def test_validate_rejects_foreign_link_click():
    reason = validate({"action": "click", "ref": 2}, _els())
    assert "домен" in reason.lower()


def test_validate_rejects_upload_without_cv():
    assert validate({"action": "upload", "ref": 3}, _els(), cv_path=None) != ""


def test_validate_allows_upload_with_cv():
    assert validate({"action": "upload", "ref": 3}, _els(), cv_path="/tmp/cv.pdf") == ""


def test_validate_allows_done_without_ref():
    assert validate({"action": "done", "ref": -1}, _els()) == ""


def test_validate_rejects_fill_on_button():
    reason = validate({"action": "fill", "ref": 1}, _els())
    assert reason != ""
    assert "fill" in reason.lower() or "text" in reason.lower()


def test_validate_rejects_fill_on_password():
    els = [{"ref": 0, "kind": "password", "label": "Пароль", "options": [], "required": True,
            "value": "", "href": "", "foreign": False}]
    assert validate({"action": "fill", "ref": 0}, els) != ""


def test_validate_rejects_upload_on_text():
    reason = validate({"action": "upload", "ref": 0}, _els(), cv_path="/tmp/cv.pdf")
    assert reason != ""
    assert "upload" in reason.lower() or "file" in reason.lower()


# --- редирект на сторонний ATS: кнопки новой страницы больше НЕ чужие ---

def test_validate_allows_same_page_button_after_ats_redirect():
    """После перехода на boards.greenhouse.io кнопка формы — не ссылка, foreign=False."""
    els = [{"ref": 0, "kind": "button", "label": "Submit application", "options": [],
            "required": False, "value": "", "href": "", "foreign": False}]
    assert validate({"action": "click", "ref": 0}, els) == ""


def test_validate_allows_link_marked_same_host():
    els = [{"ref": 0, "kind": "button", "label": "Откликнуться", "options": [], "required": False,
            "value": "", "href": "https://boards.greenhouse.io/x/apply", "foreign": False}]
    assert validate({"action": "click", "ref": 0}, els) == ""


# --- подбор варианта select под ответ LLM ---

def test_match_option_exact():
    assert match_option("Да", ["Да", "Нет"]) == "Да"


def test_match_option_ignores_trailing_period_and_case():
    assert match_option("да.", ["Да", "Нет"]) == "Да"


def test_match_option_substring():
    assert match_option("Полная занятость, офис",
                        ["Полная занятость", "Стажировка"]) == "Полная занятость"


def test_match_option_returns_empty_when_nothing_fits():
    assert match_option("Мурманск", ["Москва", "Питер"]) == ""


# --- apply: единственный код, который трогает DOM работодателя ---

class FakeLocator:
    def __init__(self, selector, calls):
        self.selector = selector
        self._calls = calls

    async def fill(self, value):
        self._calls.append(("fill", self.selector, value))

    async def select_option(self, **kw):
        self._calls.append(("select_option", self.selector, kw))

    async def set_input_files(self, path):
        self._calls.append(("set_input_files", self.selector, path))

    async def check(self):
        self._calls.append(("check", self.selector))

    async def click(self):
        self._calls.append(("click", self.selector))


class FakePage:
    def __init__(self):
        self.calls = []

    def locator(self, selector):
        return FakeLocator(selector, self.calls)

    async def wait_for_timeout(self, ms):
        self.calls.append(("wait", ms))


class RecordingAnswer:
    def __init__(self, value="Максим"):
        self.value = value
        self.asked = []

    def __call__(self, question, options, kind):
        self.asked.append((question, tuple(options), kind))
        return self.value


def _apply(action, els, answer=None, cv_path=None):
    page = FakePage()
    answer = answer if answer is not None else RecordingAnswer()
    asyncio.run(apply(page, action, els, answer, cv_path))
    return page, answer


def test_apply_fill_uses_ref_selector_and_answer():
    page, answer = _apply({"action": "fill", "ref": 0}, _els())
    assert ("fill", '[data-af-ref="0"]', "Максим") in page.calls
    assert answer.asked == [("Имя", (), "text")]


def test_apply_locator_selector_targets_only_current_ref():
    """Метка ref одна на страницу: старые data-af-ref стираются в начале COLLECT_JS."""
    page, _ = _apply({"action": "click", "ref": 1}, _els())
    assert ("click", '[data-af-ref="1"]') in page.calls


def test_apply_select_passes_matched_label():
    els = [{"ref": 0, "kind": "select", "label": "Опыт", "options": ["1 год", "5 лет"],
            "required": True, "value": "", "href": "", "foreign": False}]
    page, _ = _apply({"action": "choose", "ref": 0}, els, RecordingAnswer("5 лет."))
    assert ("select_option", '[data-af-ref="0"]', {"label": "5 лет"}) in page.calls


def test_apply_select_leaves_field_when_no_option_matches():
    els = [{"ref": 0, "kind": "select", "label": "Город", "options": ["Москва", "Питер"],
            "required": True, "value": "", "href": "", "foreign": False}]
    page, _ = _apply({"action": "choose", "ref": 0}, els, RecordingAnswer("Мурманск"))
    assert not any(c[0] == "select_option" for c in page.calls)


def test_apply_radio_checks_without_asking_llm():
    els = [{"ref": 0, "kind": "choice", "label": "Удалённо", "options": [], "required": False,
            "value": "", "href": "", "foreign": False}]
    page, answer = _apply({"action": "choose", "ref": 0}, els)
    assert ("check", '[data-af-ref="0"]') in page.calls
    assert answer.asked == []


def test_apply_check_ticks_checkbox():
    els = [{"ref": 0, "kind": "checkbox", "label": "Согласие", "options": [], "required": True,
            "value": "", "href": "", "foreign": False}]
    page, _ = _apply({"action": "check", "ref": 0}, els)
    assert ("check", '[data-af-ref="0"]') in page.calls


def test_apply_upload_sends_cv_path():
    page, _ = _apply({"action": "upload", "ref": 3}, _els(), cv_path="/tmp/cv.pdf")
    assert ("set_input_files", '[data-af-ref="3"]', "/tmp/cv.pdf") in page.calls


def test_apply_missing_ref_touches_nothing():
    page, _ = _apply({"action": "fill", "ref": 42}, _els())
    assert page.calls == []


def test_match_option_does_not_guess_short_answer_inside_long_option():
    """«Да» не должно превращаться в «Дальний Восток» — лучше отказ, чем чужой ответ."""
    assert match_option("Да", ["Дальний Восток", "Москва"]) == ""


def test_match_option_still_exact_matches_short_answer():
    assert match_option("Да", ["Да", "Нет"]) == "Да"


def test_match_option_refuses_ambiguous_substring():
    assert match_option("Разработчик", ["Разработчик Python", "Разработчик Go"]) == ""


# --- элемент из iframe: метка внутри фрейма своя, сквозной ref для неё не годится ---

def test_apply_uses_frame_local_ref_when_element_comes_from_iframe():
    els = [{"ref": 7, "local": 2, "frame": 1, "kind": "text", "label": "Имя", "options": [],
            "required": True, "value": "", "href": "", "foreign": False}]
    page, _ = _apply({"action": "fill", "ref": 7}, els)
    assert ("fill", '[data-af-ref="2"]', "Максим") in page.calls
