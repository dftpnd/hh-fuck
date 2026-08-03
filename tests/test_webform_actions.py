from autopilot.site.webform.actions import parse_action, validate


def _els():
    return [
        {"ref": 0, "kind": "text", "label": "Имя", "options": [], "required": True,
         "value": "", "origin": "https://ok.test"},
        {"ref": 1, "kind": "button", "label": "Отправить", "options": [], "required": False,
         "value": "", "origin": "https://ok.test"},
        {"ref": 2, "kind": "button", "label": "Наш телеграм", "options": [], "required": False,
         "value": "", "origin": "https://evil.test/tg"},
        {"ref": 3, "kind": "file", "label": "Резюме", "options": [], "required": True,
         "value": "", "origin": "https://ok.test"},
    ]


def test_parse_plain_json():
    assert parse_action('{"action":"fill","ref":0}') == {"action": "fill", "ref": 0, "value": ""}


def test_parse_json_in_code_fence():
    raw = 'Вот действие:\n```json\n{"action":"click","ref":1}\n```'
    assert parse_action(raw) == {"action": "click", "ref": 1, "value": ""}


def test_parse_rejects_garbage():
    assert parse_action("я не знаю что делать") is None


def test_parse_rejects_unknown_action():
    assert parse_action('{"action":"navigate","ref":0}') is None


def test_validate_ok():
    assert validate({"action": "fill", "ref": 0, "value": ""}, _els(), "https://ok.test") == ""


def test_validate_rejects_missing_ref():
    assert validate({"action": "fill", "ref": 99, "value": ""}, _els(), "https://ok.test") != ""


def test_validate_rejects_foreign_origin_click():
    reason = validate({"action": "click", "ref": 2, "value": ""}, _els(), "https://ok.test")
    assert "origin" in reason.lower() or "домен" in reason.lower()


def test_validate_rejects_upload_without_cv():
    reason = validate({"action": "upload", "ref": 3, "value": ""}, _els(), "https://ok.test",
                      cv_path=None)
    assert reason != ""


def test_validate_allows_upload_with_cv():
    assert validate({"action": "upload", "ref": 3, "value": ""}, _els(), "https://ok.test",
                    cv_path="/tmp/cv.pdf") == ""


def test_validate_allows_done_without_ref():
    assert validate({"action": "done", "ref": -1, "value": ""}, _els(), "https://ok.test") == ""
