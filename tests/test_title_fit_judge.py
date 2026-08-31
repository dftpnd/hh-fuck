"""Судья заголовка: LLM ставит вакансии балл 0-10 за соответствие целевой роли.

Эмбеддинг заголовок почти не видит (он ~1% токенов от title+body), поэтому
«Senior Go разработчик» получал 0.505 — медиану пула — и уходил в отклик с
фулстак-профиля. Судья смотрит ТОЛЬКО на заголовок и целевую роль профиля.

Сбой LLM = None («не судили»), а не 0: разница между «модель сказала нет» и
«модель не ответила» решается выше, в ранжировании.
"""
import pytest

from autopilot.llm import LlmUnavailable
from autopilot.tasks.title_fit import TitleJudge


class _Brain:
    """Заглушка LLM: отдаёт заготовленные ответы, пишет заданные вопросы."""

    def __init__(self, replies):
        self._replies = list(replies)
        self.asked = []

    def complete(self, system, user, max_tokens=None):
        self.asked.append((system, user))
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _judge(replies, target="Фронтенд и фуллстак на React/TypeScript"):
    brain = _Brain(replies)
    return TitleJudge(brain, "Ты оцениваешь заголовки вакансий.", target), brain


def test_returns_score_and_reason():
    judge, _ = _judge(['{"fit": 8, "why": "фуллстак на React"}'])
    assert judge.score("Senior Fullstack (React/Node)") == (8, "фуллстак на React")


def test_low_score_for_foreign_role():
    judge, _ = _judge(['{"fit": 2, "why": "чистый бэкенд на Go"}'])
    fit, why = judge.score("Senior Go разработчик")
    assert fit == 2
    assert "Go" in why


def test_prompt_carries_title_target_and_employer():
    judge, brain = _judge(['{"fit": 5, "why": ""}'])
    judge.score("Senior Go разработчик", employer="PERX")
    _system, user = brain.asked[0]
    assert "Senior Go разработчик" in user
    assert "PERX" in user
    assert "React/TypeScript" in user


def test_body_is_not_sent_to_llm():
    """Судим заголовок, а не описание: описание уже учтено эмбеддингом."""
    judge, brain = _judge(['{"fit": 5, "why": ""}'])
    judge.score("Senior Go разработчик")
    assert len(brain.asked[0][1]) < 600


@pytest.mark.parametrize("raw", ['{"fit": 14}', '{"fit": "99"}'])
def test_score_clamped_to_ten(raw):
    judge, _ = _judge([raw])
    assert judge.score("Кто угодно")[0] == 10


@pytest.mark.parametrize("raw", ['{"fit": -3}', '{"fit": "-1"}'])
def test_score_clamped_to_zero(raw):
    judge, _ = _judge([raw])
    assert judge.score("Кто угодно")[0] == 0


def test_float_score_rounded():
    judge, _ = _judge(['{"fit": 6.7, "why": "почти"}'])
    assert judge.score("Кто угодно")[0] == 7


def test_score_survives_prose_around_json():
    judge, _ = _judge(['Думаю так: {"fit": 9, "why": "то что нужно"} — вот.'])
    assert judge.score("Senior Frontend") == (9, "то что нужно")


@pytest.mark.parametrize("raw", ["совсем не json", "{}", '{"fit": "нормально"}'])
def test_garbage_answer_is_none(raw):
    judge, _ = _judge([raw])
    assert judge.score("Кто угодно") is None


def test_llm_unavailable_is_none():
    judge, _ = _judge([LlmUnavailable("502")])
    assert judge.score("Кто угодно") is None


def test_unexpected_exception_is_none():
    judge, _ = _judge([RuntimeError("сеть отвалилась")])
    assert judge.score("Кто угодно") is None


def test_reason_is_trimmed():
    judge, _ = _judge(['{"fit": 3, "why": "%s"}' % ("длинно " * 100)])
    assert len(judge.score("Кто угодно")[1]) <= 200


def test_retries_once_on_truncated_answer():
    """Живой DeepSeek примерно на 4% ответов обрывает JSON («{"fit»). Одна
    повторная попытка возвращает вердикт вместо дыры в пуле."""
    judge, brain = _judge(['{"fit', '{"fit": 2, "why": "бэкенд"}'])
    assert judge.score("Golang-разработчик") == (2, "бэкенд")
    assert len(brain.asked) == 2


def test_retries_only_once():
    judge, brain = _judge(['{"fit', 'опять мусор'])
    assert judge.score("Golang-разработчик") is None
    assert len(brain.asked) == 2


def test_good_answer_is_not_retried():
    judge, brain = _judge(['{"fit": 7, "why": "ок"}'])
    judge.score("Senior Fullstack")
    assert len(brain.asked) == 1


def test_llm_failure_is_not_retried():
    """Сбой транспорта уже отретраен внутри QwenBrain — второй раз не долбим."""
    judge, brain = _judge([LlmUnavailable("502")])
    assert judge.score("Кто угодно") is None
    assert len(brain.asked) == 1
