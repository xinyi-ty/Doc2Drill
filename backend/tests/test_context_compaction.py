"""Tests for token-watermark pre-flight context compaction, prefix stability, and context usage telemetry."""

from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from api.main import app
from doc2drill.agents.planner import (
    ContextSummaryOutput,
    _select_compaction_split,
    _slice_uncompacted_messages,
    estimate_tokens,
)
from doc2drill.config import get_project_config
from doc2drill.database import get_connection, init_db, set_db_path, utc_now_iso
from doc2drill.llm_client import ChatAgentRunResult


def test_token_estimation_and_compaction_split() -> None:
    """Verify bilingual token estimation and token-budget tail preservation."""
    assert estimate_tokens("") == 0
    assert estimate_tokens("操作系统虚拟内存") > estimate_tokens("OS")

    msgs = [
        {"id": f"m{i}", "role": "user" if i % 2 == 0 else "assistant", "content": "知识点复习内容。" * 40}
        for i in range(6)
    ]
    to_compact, kept_tail = _select_compaction_split(msgs, keep_recent_tokens=700)
    assert len(to_compact) >= 2
    assert len(kept_tail) >= 2
    assert to_compact + kept_tail == msgs
    assert _slice_uncompacted_messages(msgs, to_compact[-1]["id"]) == kept_tail


@pytest.mark.asyncio
async def test_chat_preflight_token_compaction_and_context_usage_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify prefix stability below watermark, auto-compaction above watermark, and detail context_usage."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "deepseek-flash")
    llm_cfg = get_project_config().llm
    monkeypatch.setattr(llm_cfg, "compact_trigger_history_tokens", 300)
    monkeypatch.setattr(llm_cfg, "compact_keep_recent_tokens", 140)
    monkeypatch.setattr(llm_cfg, "compact_max_total_tokens", 50000)

    set_db_path(tmp_path / "compaction_test.db")
    await init_db()

    now = utc_now_iso()
    conv_id = "conv-compact-1"
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "上下文压缩测试", now, now),
        )
        await conn.commit()

    recorded_calls: list[dict[str, object]] = []

    async def _fake_structured(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        if schema_model is ContextSummaryOutput:
            return ContextSummaryOutput(summary="用户正在复习操作系统时间片轮转与页表置换。")
        raise AssertionError(f"Unexpected schema_model: {schema_model}")

    async def _fake_chat(system_prompt: str, user_prompt: str, **kwargs):
        recorded_calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "history_messages": kwargs.get("history_messages") or [],
            }
        )
        return ChatAgentRunResult(reply="这是本轮的知识点详细解答。" * 12)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        with (
            patch("doc2drill.agents.planner.call_llm_structured", side_effect=_fake_structured),
            patch("api.chat_agent_service.call_llm_chat_with_tools", side_effect=_fake_chat),
        ):
            # Turn 1 & Turn 2 stay below 300 history tokens -> no compaction, identical system_prompt
            r1 = await ac.post(
                f"/api/conversations/{conv_id}/chat",
                json={"message": "什么是时间片轮转？"},
            )
            assert r1.status_code == 200
            u1 = r1.json()["context_usage"]
            assert u1["compacted_this_turn"] is False
            assert u1["has_summary"] is False

            r2 = await ac.post(
                f"/api/conversations/{conv_id}/chat",
                json={"message": "时间片太大会怎样？"},
            )
            assert r2.status_code == 200
            assert recorded_calls[0]["system_prompt"] == recorded_calls[1]["system_prompt"]
            assert len(recorded_calls[1]["history_messages"]) == 2

            # Turn 3: previous 4 messages already exceed 300 history tokens -> triggers pre-flight compaction
            r3 = await ac.post(
                f"/api/conversations/{conv_id}/chat",
                json={"message": "那多级反馈队列呢？"},
            )
            assert r3.status_code == 200
            u3 = r3.json()["context_usage"]
            assert u3["compacted_this_turn"] is True
            assert u3["has_summary"] is True
            assert "时间片轮转" in u3["context_summary"]
            # System prompt now embeds the compacted summary; history_messages dropped older turns
            assert "时间片轮转" in str(recorded_calls[2]["system_prompt"])
            assert len(recorded_calls[2]["history_messages"]) == 2

            # Detail endpoint preserves all 6 UI messages while reporting compacted context_usage
            detail = (await ac.get(f"/api/conversations/{conv_id}/detail")).json()
            assert len(detail["messages"]) == 6
            assert detail["context_usage"]["has_summary"] is True
            assert detail["context_usage"]["uncompacted_messages"] < 6
