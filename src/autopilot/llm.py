"""Клиент к LLM по OpenAI-совместимому API (DeepSeek Platform по умолчанию).

Провайдер задаётся через настройки (LLM_BASE_URL / LLM_MODEL / LLM_API_KEY),
поэтому один и тот же клиент работает с DeepSeek, OpenAI или локальным vLLM.

Нюанс vLLM/Qwen3 (LLM_DISABLE_THINKING=true): у Qwen3 нужно принудительно
выключать режим "thinking", иначе модель тратит весь бюджет токенов на
<think>...</think> и возвращает пустой ответ. Делается это через extra_body ->
chat_template_kwargs. Для DeepSeek/OpenAI этот флаг должен быть false, иначе
запрос упадёт на неизвестном параметре.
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
