"""Клиент к локальному vLLM (Qwen3), OpenAI-совместимый API.

Ключевой нюанс, унаследованный из проекта mc-llm-bot: у Qwen3 нужно
принудительно выключать режим "thinking", иначе модель тратит весь
бюджет токенов на <think>...</think> и возвращает пустой ответ.
Делается это через extra_body -> chat_template_kwargs, который vLLM
пробрасывает в шаблон чата.
"""
from __future__ import annotations

import json
from typing import Any

from loguru import logger
from openai import OpenAI
from tenacity import retry, stop_after_attempt, wait_exponential

from .config import Settings


class QwenBrain:
    def __init__(self, settings: Settings) -> None:
        self._model = settings.llm_model
        self._max_tokens = settings.llm_max_tokens
        self._disable_thinking = settings.llm_disable_thinking
        self._client = OpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key or "EMPTY",
        )

    def _extra_body(self) -> dict[str, Any]:
        if self._disable_thinking:
            return {"chat_template_kwargs": {"enable_thinking": False}}
        return {}

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=1, max=10))
    def complete(self, system: str, user: str) -> str:
        logger.debug("LLM запрос: model={} tokens<={}", self._model, self._max_tokens)
        resp = self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=self._max_tokens,
            temperature=0.6,
            extra_body=self._extra_body(),
        )
        content = (resp.choices[0].message.content or "").strip()
        if not content:
            raise RuntimeError("LLM вернула пустой ответ (проверьте enable_thinking=false)")
        return content

    def complete_json(self, system: str, user: str) -> dict[str, Any]:
        """Ответ, из которого пытаемся вытащить JSON-объект."""
        raw = self.complete(system, user)
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end != -1:
            try:
                return json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                logger.warning("Не удалось распарсить JSON из ответа LLM: {}", raw)
        return {}
