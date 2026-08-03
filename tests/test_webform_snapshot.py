from autopilot.site.webform.snapshot import MAX_ELEMENTS, MAX_LABEL, render, trim


def _el(ref, **kw):
    base = {"ref": ref, "kind": "text", "label": f"поле {ref}", "options": [],
            "required": False, "value": "", "origin": "https://example.com"}
    base.update(kw)
    return base


def test_trim_cuts_to_max_elements():
    got = trim([_el(i) for i in range(MAX_ELEMENTS + 20)])
    assert len(got) == MAX_ELEMENTS
    assert [e["ref"] for e in got] == list(range(MAX_ELEMENTS))


def test_trim_cuts_long_labels():
    got = trim([_el(0, label="я" * (MAX_LABEL + 50))])
    assert len(got[0]["label"]) == MAX_LABEL


def test_trim_keeps_short_input_intact():
    src = [_el(0, kind="choice", options=["да", "нет"], required=True)]
    assert trim(src) == src


def test_render_lists_kind_label_and_options():
    text = render([_el(0, kind="choice", label="Опыт", options=["1 год", "5 лет"]),
                   _el(1, kind="button", label="Отправить")])
    assert "0" in text and "Опыт" in text and "1 год" in text
    assert "1" in text and "Отправить" in text
