from dataclasses import dataclass

from autopilot.tasks.triage import ANSWERABLE, NEEDS_USER, NOISE, MessageTriage


@dataclass
class Msg:
    id: str = "m1"
    author: str = "employer"
    text: str = ""
    author_name: str = "Аделина"


class FakeBrain:
    def __init__(self, route="answer"):
        self.route = route
        self.calls = 0

    def complete_json(self, system, user):
        self.calls += 1
        self.last_user = user
        return {"route": self.route}


class Boom:
    def complete_json(self, system, user):
        raise RuntimeError("LLM недоступна")


def _thread(text, author_name="Аделина"):
    return [Msg(id="m0", author="me", text="Без сопроводительного письма", author_name=""),
            Msg(text=text, author_name=author_name)]


def test_answerable_question_from_human_recruiter():
    brain = FakeBrain("answer")
    route = MessageTriage(brain).classify(_thread(
        "Готовы ли выполнить ТЗ? И на какой грейд вы оценили бы себя? "
        "И подходит ли Вам оформление по ГПХ или ИП?"
    ))
    assert route == ANSWERABLE
    assert "живой рекрутёр" in brain.last_user


def test_needs_user_when_slots_or_money():
    brain = FakeBrain("user")
    route = MessageTriage(brain).classify(_thread(
        "Напишите временные слоты, когда вам будет удобно провести собеседование."
    ))
    assert route == NEEDS_USER


def test_none_route_is_noise():
    brain = FakeBrain("none")
    route = MessageTriage(brain).classify(_thread(
        "Благодарим за интерес. На данный момент мы продолжаем рассматривать кандидатов."
    ))
    assert route == NOISE


def test_assistant_digest_short_circuits_llm():
    brain = FakeBrain("answer")
    route = MessageTriage(brain).classify(_thread(
        "ИИ-Помощник получил согласие соискателя откликнуться на вакансию, уточнил "
        "следующую информацию.\n\nВ разговоре с кандидатом я узнал:\n- Опыт с TypeORM? "
        "Ответ:\n- Да, работал.",
        author_name="ИИ-помощник",
    ))
    assert route == NOISE
    assert brain.calls == 0


def test_vacancy_invitation_short_circuits_llm():
    brain = FakeBrain("answer")
    route = MessageTriage(brain).classify(_thread(
        "Ответьте на приглашение, даже если оно вам не интересно. "
        "Отправить ответ можно одной кнопкой:",
        author_name="Бот-помощник Хэдди",
    ))
    assert route == NOISE
    assert brain.calls == 0


def test_llm_failure_falls_back_to_user():
    assert MessageTriage(Boom()).classify(_thread("Готовы обсудить детали?")) == NEEDS_USER


def test_unknown_route_falls_back_to_user():
    assert MessageTriage(FakeBrain("что-то своё")).classify(
        _thread("Готовы обсудить детали?")
    ) == NEEDS_USER


def test_bot_sender_not_marked_human_in_prompt():
    brain = FakeBrain("answer")
    MessageTriage(brain).classify(_thread("Какой у вас опыт с Postgres?", author_name="ИИ-помощник"))
    assert "живой рекрутёр" not in brain.last_user
