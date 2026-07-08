from autopilot.tasks.positive import PositiveClassifier


class FakeBrain:
    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = 0

    def complete_json(self, system, user):
        self.calls += 1
        return self.verdict


def test_no_keyword_skips_llm():
    brain = FakeBrain({"positive": True})
    assert PositiveClassifier(brain).is_positive("Пришлите тестовое задание") is False
    assert brain.calls == 0  # LLM не звали


def test_keyword_and_llm_confirms():
    brain = FakeBrain({"positive": True})
    assert PositiveClassifier(brain).is_positive("Хотим пригласить вас") is True
    assert brain.calls == 1


def test_keyword_but_llm_rejects():
    brain = FakeBrain({"positive": False})
    assert PositiveClassifier(brain).is_positive("Готовы предложить тест") is False


def test_llm_error_returns_false():
    class Boom:
        def complete_json(self, system, user):
            raise RuntimeError("llm down")

    assert PositiveClassifier(Boom()).is_positive("Приглашаем на собеседование") is False
