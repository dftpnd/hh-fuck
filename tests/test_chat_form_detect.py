from dataclasses import dataclass

from autopilot.tasks.chat_rules import find_form_link_in


@dataclass
class Msg:
    id: str = "m1"
    author: str = "employer"
    text: str = ""
    author_name: str = "Лев"


def test_finds_non_google_form_by_intent_word():
    msgs = [Msg(text="Здравствуйте!"),
            Msg(text="нужно заполнить анкету по ссылке: "
                     "https://global-generations.com/careers/jobs/fullstack")]
    assert find_form_link_in(msgs) == "https://global-generations.com/careers/jobs/fullstack"


def test_finds_link_not_in_last_message():
    msgs = [Msg(text="анкета: https://forms.yandex.ru/u/1/"),
            Msg(text="ждём вас")]
    assert find_form_link_in(msgs) == "https://forms.yandex.ru/u/1/"


def test_skips_our_own_messages():
    msgs = [Msg(author="me", text="моя анкета: https://forms.gle/mine")]
    assert find_form_link_in(msgs) is None


def test_prefers_latest_employer_link():
    msgs = [Msg(text="анкета: https://forms.gle/old"),
            Msg(text="нет, вот новая анкета: https://forms.gle/new")]
    assert find_form_link_in(msgs) == "https://forms.gle/new"


def test_plain_chat_has_no_form():
    assert find_form_link_in([Msg(text="расскажите про опыт")]) is None
