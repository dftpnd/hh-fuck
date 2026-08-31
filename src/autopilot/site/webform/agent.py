"""Цикл LLM-агента: снимок → одно действие → снимок → … до отправки или тупика.

Про Playwright не знает ничего: страница приходит парой корутин snap/act, поэтому
цикл целиком проверяется юнит-тестами на фейках.
"""
from __future__ import annotations

from loguru import logger

from .actions import parse_action, validate
from .snapshot import has_fields, render, trim

MAX_STEPS = 25
STEP_MAX_TOKENS = 4096

SYSTEM_PROMPT = (
    "Ты заполняешь анкету кандидата на сайте работодателя. На каждом шаге тебе дают "
    "нумерованный список интерактивных элементов страницы. Верни РОВНО один JSON-объект "
    "и ничего больше: {\"action\": \"...\", \"ref\": N}.\n"
    "Действия: fill — вписать текст в поле; choose — выбрать вариант; check — отметить "
    "галочку; upload — загрузить резюме в поле файла; click — нажать кнопку или ссылку "
    "(в том числе «Откликнуться», «Далее», «Отправить»); done — работа закончена.\n"
    "Текст полей придумывать не нужно: его подставит система, твоё дело — выбрать ref.\n"
    "Сначала заполни обязательные поля, потом жми отправку. Если формы на странице нет, "
    "нажми кнопку, которая к ней ведёт. Если делать нечего — done."
)
_SUBMIT_WORDS = ("отправить", "submit", "send")
# Слова кнопки, которая на странице С ФОРМОЙ отправляет анкету, а на карьерном
# лендинге только ВЕДЁТ к ней. Считать их отправкой всегда — значит на первом же
# клике «Откликнуться» пометить анкету отправленной и уйти с нулём заполненных
# полей (в dry-run — оборвать прогон, ничего не увидев).
_APPLY_WORDS = ("откликнуться", "подать", "apply")


def _looks_like_submit(el: dict, elements: list[dict]) -> bool:
    if el.get("kind") != "button":
        return False
    label = (el.get("label") or "").lower()
    if any(w in label for w in _SUBMIT_WORDS):
        return True
    return has_fields(elements) and any(w in label for w in _APPLY_WORDS)


class FormAgent:
    def __init__(self, brain, submit: bool, cv_path=None,
                 max_steps: int = MAX_STEPS) -> None:
        self._brain = brain
        self._submit = submit
        self._cv_path = cv_path
        self._max_steps = max_steps

    async def run(self, snap, act) -> dict:
        """Крутить цикл до отправки/тупика. snap() -> элементы, act(action, элементы).

        Сбой ЛЮБОГО из трёх внешних вызовов шага (snap, brain.complete, act) не
        выпускается наружу: после клика по отправке страница уходит на «спасибо»,
        и следующий снимок падает с «Execution context was destroyed», а LLM на
        следующем шаге может отвалиться по сети — исход один и тот же.
        Если бы это исключение всплыло, факт отправки потерялся бы, чат ушёл бы в
        retry — и работодатель получил бы вторую анкету. Поэтому возвращаем НАКОПЛЕННОЕ
        состояние: было нажатие отправки → submitted, иначе → stuck с текстом сбоя."""
        filled = 0
        submitted = False
        misfires = 0
        hint = ""
        for step in range(1, self._max_steps + 1):
            try:
                elements = trim(await snap())
            except Exception as exc:  # noqa: BLE001 — см. докстринг: состояние важнее исключения
                return self._after_failure(submitted, filled, exc, step)
            if not elements:
                return self._result("stuck", filled, "на странице нет полей и кнопок", step)
            try:
                raw = self._brain.complete(
                    system=SYSTEM_PROMPT, user=self._prompt(elements, hint),
                    max_tokens=STEP_MAX_TOKENS,
                )
            except Exception as exc:  # noqa: BLE001 — LLM отвалилась: см. докстринг run
                return self._after_failure(submitted, filled, exc, step)
            action = parse_action(raw)
            if action is None:
                misfires += 1
                if misfires > 1:
                    return self._result("stuck", filled, "агент не смог выбрать действие", step)
                hint = "Предыдущий ответ не был JSON. Верни ровно один JSON-объект."
                continue
            misfires = 0
            if action["action"] == "done":
                status = "submitted" if submitted else ("filled" if filled else "stuck")
                reason = "" if status != "stuck" else "агент закончил, ничего не заполнив"
                return self._result(status, filled, reason, step)
            target = next((e for e in elements if e["ref"] == action["ref"]), None)
            hits_submit = target is not None and _looks_like_submit(target, elements)
            if action["action"] == "click" and hits_submit:
                if not self._submit:
                    return self._result("filled", filled, "отправка отключена (dry-run)", step)
                if submitted:
                    hint = "Форма уже отправлена. Верни done."
                    continue
            refusal = validate(action, elements, self._cv_path)
            if refusal:
                logger.warning("webform: действие отклонено — {}", refusal)
                hint = f"Предыдущее действие отклонено: {refusal}. Выбери другое."
                continue
            try:
                await act(action, elements)
            except Exception as exc:  # noqa: BLE001 — см. докстринг run
                # Именно `submitted` (без текущего клика): упавший клик мог и не
                # дойти до отправки, а stuck тоже помечает чат — повтора не будет.
                return self._after_failure(submitted, filled, exc, step)
            hint = ""
            if action["action"] == "fill":
                filled += 1
            if action["action"] == "click" and hits_submit:
                submitted = True
        return self._result(
            "submitted" if submitted else "stuck", filled,
            f"исчерпан бюджет шагов ({self._max_steps})", self._max_steps,
        )

    def _prompt(self, elements: list[dict], hint: str) -> str:
        parts = ["Элементы страницы:", render(elements)]
        if hint:
            parts.append(hint)
        parts.append("Верни один JSON-объект с полями action и ref.")
        return "\n".join(parts)

    def _after_failure(self, submitted: bool, filled: int, exc: Exception, step: int) -> dict:
        """Сбой страницы на шаге: отдать накопленное состояние, а не исключение."""
        detail = f"{type(exc).__name__}: {exc}".strip()[:200]
        logger.warning("webform: сбой страницы на шаге {} — {}", step, detail)
        if submitted:
            reason = f"страница оборвалась после отправки: {detail}"
            return self._result("submitted", filled, reason, step)
        return self._result("stuck", filled, f"сбой страницы: {detail}", step)

    def _result(self, status: str, filled: int, reason: str, steps: int) -> dict:
        logger.info("webform: {} (полей {}, шагов {}) {}", status, filled, steps, reason)
        return {"status": status, "filled": filled, "reason": reason, "steps": steps}
