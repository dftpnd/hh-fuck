import asyncio

import httpx
import numpy as np
import openai
import pytest
from tenacity import wait_none

from autopilot import embed
from autopilot.llm import LlmUnavailable, QwenBrain
from autopilot.store import Store
from autopilot.tasks.listings import ListingHunter


class _Settings:
    llm_model = "deepseek-chat"
    llm_max_tokens = 8
    llm_disable_thinking = False
    llm_base_url = "https://api.deepseek.com/v1"
    llm_api_key = "k"


class _Completions:
    def __init__(self, exc):
        self._exc = exc
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        raise self._exc


class _Client:
    def __init__(self, exc):
        self.completions = _Completions(exc)
        self.chat = self


def _brain(exc):
    brain = QwenBrain(_Settings())
    brain._client = _Client(exc)
    return brain


def _bad_request():
    req = httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    resp = httpx.Response(400, request=req)
    return openai.BadRequestError(
        "The supported API model names are deepseek-v4-pro or deepseek-v4-flash, "
        "but you passed deepseek-chat.",
        response=resp,
        body=None,
    )


def test_permanent_error_raises_without_retry():
    brain = _brain(_bad_request())
    with pytest.raises(LlmUnavailable):
        brain.complete("s", "u")
    assert brain._client.completions.calls == 1


def test_transient_error_retries_then_unavailable(monkeypatch):
    monkeypatch.setattr(QwenBrain._request.retry, "wait", wait_none())
    req = httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    brain = _brain(openai.APIConnectionError(request=req))
    with pytest.raises(LlmUnavailable):
        brain.complete("s", "u")
    assert brain._client.completions.calls == 3


class _StubEmbedder:
    def encode_one(self, text):
        return np.array([1.0, 0.0], dtype=np.float32)


class _FakeAdapter:
    """Работодатель задал вопрос в форме — ответ на него идёт через LLM."""

    async def read_listing_details(self, listing):
        return "полное описание rust"

    async def open_response(self, listing):
        pass

    async def submit_response(self, listing, text, answer_question):
        answer_question("Есть опыт с Rust?", [])


class _OkGuard:
    async def allow(self, kind, context, proposed):
        return True


class _RaisingAnswerer:
    def answer(self, question, jd):
        raise LlmUnavailable("400: модель отвергнута провайдером")


class _Flt:
    daily_limit = 100
    max_per_run = 5


def _vec():
    return embed.to_blob(np.array([1.0, 0.0], dtype=np.float32))


def test_apply_leaves_vacancy_in_pool_on_llm_unavailable(tmp_path):
    store = Store(tmp_path / "t.db")
    store.enqueue("p", "Rust", "1", "Rust dev", "https://hh.ru/vacancy/1", "rust", _vec())
    store.enrich_row("p", "1", "полное описание rust", "2026-07-01", _vec())
    hunter = ListingHunter(
        adapter=_FakeAdapter(), store=store, guard=_OkGuard(),
        flt=_Flt(), letter="письмо", contacts="контакты", answerer=_RaisingAnswerer(),
        embedder=_StubEmbedder(), profile="p", profile_text="резюме",
    )
    handled = asyncio.run(hunter.apply_from_queue())
    assert handled == 1
    assert not store.has_application("p", "1")
    assert store.stats("p").get("failed", 0) == 0
