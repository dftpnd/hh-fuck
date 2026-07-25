from autopilot.tasks.chat_dialog import dedash


def test_connector_dash_becomes_comma():
    assert dedash("CI/CD входило в зону, автоматизация") == \
        "CI/CD входило в зону, автоматизация"
    assert dedash("Опыт с Kubernetes — большой, поднимал Istio") == \
        "Опыт с Kubernetes, большой, поднимал Istio"


def test_en_dash_also_removed():
    assert "–" not in dedash("Готов – от 200 000")
    assert "—" not in dedash("работал — с микросервисами")


def test_hyphenated_words_untouched():
    assert dedash("React-разработчик, backend-сервисы") == \
        "React-разработчик, backend-сервисы"


def test_leading_dash_stripped():
    assert dedash("— Да, готов") == "Да, готов"
