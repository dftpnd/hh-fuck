from autopilot.tasks import chat_rules


def test_has_contacts_detects_phone():
    assert chat_rules.has_contacts("Звоните +7 917 899-23-03")
    assert chat_rules.has_contacts("мой тел 89178992303")


def test_has_contacts_detects_telegram_and_email():
    assert chat_rules.has_contacts("пишите в тг @recruiter_ivan")
    assert chat_rules.has_contacts("почта hr@company.ru жду резюме")
    assert chat_rules.has_contacts("https://t.me/hr_company")


def test_has_contacts_false_on_plain_text():
    assert not chat_rules.has_contacts("Расскажите про ваш опыт с React?")
    assert not chat_rules.has_contacts("")


def test_has_contacts_ignores_long_number_ids():
    assert not chat_rules.has_contacts("вакансия id 98765432101")
    assert not chat_rules.has_contacts("Артикул заказа 1234567890")


def test_positive_keyword_hit():
    assert chat_rules.positive_keyword_hit("Хотим пригласить вас на собеседование")
    assert chat_rules.positive_keyword_hit("Готовы предложить оффер")
    assert not chat_rules.positive_keyword_hit("Пришлите тестовое задание до пятницы")


def test_positive_keyword_hit_invitation_to_talk():
    assert chat_rules.positive_keyword_hit(
        "Когда будет удобно пообщаться по видео и обсудить вакансию и ваш опыт?"
    )
    assert chat_rules.positive_keyword_hit("Хотели бы с вами связаться и обсудить детали")
    assert chat_rules.positive_keyword_hit("У вас интересное резюме")
    assert not chat_rules.positive_keyword_hit("Уточните ваш опыт работы с Postgres")


def test_find_form_link_known_hosts():
    assert (
        chat_rules.find_form_link("Заполните, пожалуйста: https://forms.yandex.ru/u/abc123/")
        == "https://forms.yandex.ru/u/abc123/"
    )
    assert (
        chat_rules.find_form_link("анкета тут https://company.typeform.com/to/Xy9.")
        == "https://company.typeform.com/to/Xy9"
    )


def test_find_form_link_generic_url_with_intent():
    assert (
        chat_rules.find_form_link("Пришлите ответы, заполнить нужно тут: https://acme.ru/apply?id=7")
        == "https://acme.ru/apply?id=7"
    )
    assert (
        chat_rules.find_form_link("Наша анкета кандидата: https://hr.acme.ru/q")
        == "https://hr.acme.ru/q"
    )


def test_find_form_link_none_without_intent():
    assert chat_rules.find_form_link("Посмотрите наш сайт https://acme.ru про компанию") is None
    assert chat_rules.find_form_link("Расскажите про опыт с React") is None
    assert chat_rules.find_form_link("") is None
