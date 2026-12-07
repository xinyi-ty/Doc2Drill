"""Tests for Batch 2 fixes: length truncation max_tokens expansion (BUG-003) and reasoning_effort fallback."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import openai
import pytest
from pydantic import BaseModel

from src.core.llm_client import (
    ResolvedLLMConfig,
    _invoke_completion,
    call_llm_structured,
)


class _DummySummary(BaseModel):
    summary: str


def _fake_completion(content: str, finish_reason: str = "stop") -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=finish_reason,
                message=SimpleNamespace(content=content),
            )
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=10, prompt_tokens_details=None),
    )


@pytest.mark.asyncio
async def test_call_llm_structured_expands_max_tokens_on_length_truncation() -> None:
    """When finish_reason=='length' truncates JSON, retry must expand max_tokens."""
    seen_max_tokens: list[int] = []

    async def _fake_invoke(
        _client: object,
        *,
        role: str,
        model: str,
        req_kwargs: dict[str, object],
        usage_context: object,
    ) -> SimpleNamespace:
        mt = int(req_kwargs["max_tokens"])  # type: ignore[arg-type]
        seen_max_tokens.append(mt)
        if len(seen_max_tokens) == 1:
            return _fake_completion('{"summary":"被截断', finish_reason="length")
        return _fake_completion('{"summary":"完整摘要"}', finish_reason="stop")

    fake_cfg = ResolvedLLMConfig(
        api_key="sk-test",
        base_url="https://api.example.com/v1",
        model="deepseek-flash",
    )

    class _FakeCM:
        async def __aenter__(self) -> tuple[MagicMock, ResolvedLLMConfig]:
            return MagicMock(), fake_cfg

        async def __aexit__(self, *_args: object) -> None:
            return None

    with (
        patch("src.core.llm_client._managed_llm_client", return_value=_FakeCM()),
        patch("src.core.llm_client._invoke_completion", side_effect=_fake_invoke),
    ):
        res = await call_llm_structured(
            "sys",
            "user",
            _DummySummary,
            role="agent1",
            max_tokens=512,
            max_retries=2,
            reasoning_effort="low",
        )

    assert res.summary == "完整摘要"
    assert seen_max_tokens == [512, 1536]


@pytest.mark.asyncio
async def test_invoke_completion_falls_back_when_reasoning_effort_unsupported() -> None:
    """HTTP 400 rejecting reasoning_effort retries once without that parameter."""
    calls: list[dict[str, object]] = []

    async def _fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if len(calls) == 1:
            req = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
            resp = httpx.Response(400, request=req)
            raise openai.BadRequestError(
                "Unrecognized request argument supplied: reasoning_effort",
                response=resp,
                body={"error": {"message": "Unrecognized request argument: reasoning_effort"}},
            )
        return _fake_completion('{"summary":"ok"}', finish_reason="stop")

    fake_client = MagicMock()
    fake_client.chat.completions.create = AsyncMock(side_effect=_fake_create)

    with patch("src.core.llm_client._record_usage", AsyncMock()):
        resp = await _invoke_completion(
            fake_client,
            role="agent1",
            model="test-model",
            req_kwargs={
                "model": "test-model",
                "messages": [{"role": "user", "content": "hi"}],
                "max_tokens": 1024,
                "reasoning_effort": "low",
            },
            usage_context=None,
        )

    assert resp.choices[0].message.content == '{"summary":"ok"}'
    assert len(calls) == 2
    assert "reasoning_effort" in calls[0]
    assert "reasoning_effort" not in calls[1]
