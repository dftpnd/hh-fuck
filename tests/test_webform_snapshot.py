from autopilot.site.webform.snapshot import (
    COLLECT_JS,
    MAX_ELEMENTS,
    MAX_LABEL,
    has_fields,
    render,
    trim,
)


def _el(ref, **kw):
    base = {"ref": ref, "kind": "text", "label": f"поле {ref}", "options": [],
            "required": False, "value": "", "href": "", "foreign": False}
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


# --- метки ref: старые обязаны стираться до сбора новых (иначе строгий локатор
# ловит два узла: спрятанный элемент прошлого шага и новый с тем же номером) ---

def test_collect_js_clears_stale_ref_stamps():
    assert "removeAttribute('data-af-ref')" in COLLECT_JS


def test_collect_js_clears_before_it_stamps():
    clear_at = COLLECT_JS.index("removeAttribute('data-af-ref')")
    stamp_at = COLLECT_JS.index("setAttribute('data-af-ref'")
    assert clear_at < stamp_at


def test_collect_js_clears_whole_document_not_just_form():
    assert "document.querySelectorAll('[data-af-ref]')" in COLLECT_JS


# --- ссылки и чужой хост считаются в самой странице, по живому location ---

def test_collect_js_marks_foreign_against_live_location():
    assert "location.host" in COLLECT_JS
    assert "foreign:" in COLLECT_JS
    assert "href:" in COLLECT_JS


def test_collect_js_only_anchors_can_be_foreign():
    body = COLLECT_JS[COLLECT_JS.index("const foreign="):]
    assert "tagName.toLowerCase()!=='a'" in body[:body.index("};")]


def test_collect_js_marks_password_inputs():
    assert "'password'" in COLLECT_JS


# --- подпись поля: ближайший предшествующий текст, а не склейка соседних меток ---

def test_collect_js_prefers_nearest_preceding_text():
    assert "previousElementSibling" in COLLECT_JS


def test_collect_js_ancestor_fallback_uses_own_text_nodes_only():
    assert "nodeType===3" in COLLECT_JS


def test_collect_js_rejects_overlong_label_candidates():
    assert "length<=MAXL" in COLLECT_JS


# --- обрезка: поля анкеты и кнопки её фрейма важнее меню лендинга ---

def test_trim_keeps_form_fields_pushed_out_by_landing_chrome():
    chrome = [_el(i, kind="button", label=f"меню {i}", frame=0) for i in range(MAX_ELEMENTS)]
    form = [_el(MAX_ELEMENTS, kind="text", label="Имя", frame=1),
            _el(MAX_ELEMENTS + 1, kind="button", label="ОТПРАВИТЬ ЗАЯВКУ", frame=1)]
    got = trim(chrome + form)
    refs = [e["ref"] for e in got]
    assert len(got) == MAX_ELEMENTS
    assert MAX_ELEMENTS in refs and MAX_ELEMENTS + 1 in refs
    assert refs == sorted(refs)


def test_trim_without_fields_keeps_head_of_page():
    src = [_el(i, kind="button", label=f"меню {i}") for i in range(MAX_ELEMENTS + 5)]
    assert [e["ref"] for e in trim(src)] == list(range(MAX_ELEMENTS))


def test_has_fields_ignores_buttons_only_page():
    assert not has_fields([_el(0, kind="button", label="ОТКЛИКНУТЬСЯ")])
    assert has_fields([_el(0, kind="button"), _el(1, kind="text")])
