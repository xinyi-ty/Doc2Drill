"""Tests for SSE chat streaming, ThinkTagStreamFilter, tool_trace, and cancellation."""

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from openai import APIStatusError
from pydantic import BaseModel

from api.main import app
from api.quiz_service import _background_tasks
from doc2drill.agents.generator import GeneratedQuestion
from doc2drill.config import get_project_config
from doc2drill.database import get_connection, init_db, set_db_path, utc_now_iso
from doc2drill.llm_client import ThinkTagStreamFilter, call_llm_chat_with_tools
from doc2drill.tooling import ToolRegistry, ToolSpec


def test_think_tag_stream_filter_edge_cases() -> None:
    """Verify cross-chunk <think> stripping preserves normal '<' comparisons."""
    flt = ThinkTagStreamFilter()
    chunks = [
        "若 a < b 且 ",
        "<TH",
        "INK>内部推理步骤",
        "</thi",
        "nk>**核心结论**如下。",
        "<think>第二段思考</think>补充说明。",
    ]
    out_parts: list[str] = []
    entered_count = 0
    for ch in chunks:
        vis, entered = flt.feed(ch)
        if vis:
            out_parts.append(vis)
        if entered:
            entered_count += 1
    tail = flt.flush()
    if tail:
        out_parts.append(tail)

    assert entered_count == 2
    assert "".join(out_parts) == "若 a < b 且 **核心结论**如下。补充说明。"


def _make_stream_chunk(
    *,
    content: str | None = None,
    reasoning: str | None = None,
    tool_calls: list[SimpleNamespace] | None = None,
    usage: SimpleNamespace | None = None,
) -> SimpleNamespace:
    delta = SimpleNamespace(
        content=content,
        reasoning_content=reasoning,
        tool_calls=tool_calls,
    )
    choices = [SimpleNamespace(delta=delta)] if any(
        x is not None for x in (content, reasoning, tool_calls)
    ) else []
    return SimpleNamespace(choices=choices, usage=usage)


async def _async_iter(items: list[SimpleNamespace]):
    for item in items:
        yield item


@pytest.mark.asyncio
async def test_streaming_tool_calls_stream_options_fallback_and_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify streaming tool_calls reassembly, stream_options 400 fallback, and usage."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    set_db_path(tmp_path / "stream_fallback.db")
    await init_db()

    conv_id = "conv-sf-1"
    now = utc_now_iso()
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'T', ?, ?)",
            (conv_id, now, now),
        )
        await conn.commit()

    class _PingArgs(BaseModel):
        topic: str

    async def _ping_handler(args: _PingArgs, _ctx: object) -> dict[str, object]:
        return {"ok": True, "topic": args.topic}

    registry = ToolRegistry()
    registry.register(ToolSpec("ping_tool", "ping", _PingArgs, _ping_handler))

    events: list[dict[str, object]] = []

    async def _on_event(evt: dict[str, object]) -> None:
        events.append(evt)

    create_calls: list[dict[str, object]] = []

    async def _fake_create(**kwargs: object):
        create_calls.append(dict(kwargs))
        if len(create_calls) == 1:
            assert "stream_options" in kwargs
            fake_resp = httpx.Response(
                400,
                request=httpx.Request(
                    "POST", "https://api.example.com/v1/chat/completions"
                ),
            )
            raise APIStatusError(
                "Unsupported parameter: stream_options",
                response=fake_resp,
                body={"error": "stream_options"},
            )
        if len(create_calls) == 2:
            assert "stream_options" not in kwargs
            tc1 = SimpleNamespace(
                index=0,
                id="call_p1",
                function=SimpleNamespace(name="ping_", arguments='{"top'),
            )
            tc2 = SimpleNamespace(
                index=0,
                id=None,
                function=SimpleNamespace(name="tool", arguments='ic": "OS"}'),
            )
            return _async_iter(
                [
                    _make_stream_chunk(content="先查一下"),
                    _make_stream_chunk(tool_calls=[tc1]),
                    _make_stream_chunk(tool_calls=[tc2]),
                ]
            )
        return _async_iter(
            [
                _make_stream_chunk(reasoning="思考中"),
                _make_stream_chunk(content="<think>隐藏</think>**最终"),
                _make_stream_chunk(
                    content="答案**",
                    usage=SimpleNamespace(
                        prompt_tokens=80,
                        completion_tokens=20,
                        prompt_tokens_details=SimpleNamespace(cached_tokens=10),
                    ),
                ),
            ]
        )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_create)),
        close=AsyncMock(),
    )

    with patch("doc2drill.llm_client.AsyncOpenAI", return_value=fake_client):
        res = await call_llm_chat_with_tools(
            "sys",
            "usr",
            registry=registry,
            tool_context=None,
            on_event=_on_event,
            stream_text=True,
            usage_context={"conversation_id": conv_id},
        )

    assert res.reply == "**最终答案**"
    assert res.used_tools is True
    event_types = [str(e["type"]) for e in events]
    assert "clear_draft" in event_types
    assert "tool_start" in event_types
    assert "tool_end" in event_types
    assert "status" in event_types
    assert "delta" in event_types
    assert "".join(str(e["content"]) for e in events if e["type"] == "delta") == "先查一下**最终答案**"

    async with get_connection() as conn:
        row = await (
            await conn.execute(
                "SELECT COUNT(*) AS cnt FROM llm_usage_logs WHERE conversation_id = ?",
                (conv_id,),
            )
        ).fetchone()
    assert int(row["cnt"]) == 2


def _parse_sse_payload(raw_text: str) -> list[tuple[str, dict[str, object]]]:
    frames: list[tuple[str, dict[str, object]]] = []
    for block in raw_text.split("\n\n"):
        lines = [ln for ln in block.splitlines() if ln and not ln.startswith(":")]
        if not lines:
            continue
        evt_name = "message"
        data_lines: list[str] = []
        for ln in lines:
            if ln.startswith("event:"):
                evt_name = ln[6:].strip()
            elif ln.startswith("data:"):
                data_lines.append(ln[5:].strip())
        if data_lines:
            frames.append((evt_name, json.loads("\n".join(data_lines))))
    return frames


@pytest.mark.asyncio
async def test_sse_stream_endpoint_e2e_and_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify /chat/stream emits status/tool_start/tool_end/delta/done and persists tool_trace."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    monkeypatch.setattr(get_project_config().quiz_generation, "enable_reviewer", False)
    set_db_path(tmp_path / "sse_e2e.db")
    await init_db()
    now = utc_now_iso()

    conv_id = str(uuid.uuid4())
    doc_id = str(uuid.uuid4())
    mod_id = str(uuid.uuid4())
    chunk_id = str(uuid.uuid4())

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'SSE', ?, ?)",
            (conv_id, now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'os.md', 'study_material', '进程调度', 4, ?)",
            (doc_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at) VALUES (?, ?, ?, 0, '调度', '时间片轮转适合分时系统。', '时间片', 12, ?)",
            (chunk_id, doc_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO knowledge_modules (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at) VALUES (?, ?, '进程调度', '时间片', ?, ?, 0, ?)",
            (mod_id, conv_id, json.dumps([doc_id]), json.dumps([chunk_id]), now),
        )
        await conn.commit()

    round_no = 0

    async def _fake_create(**kwargs: object):
        nonlocal round_no
        round_no += 1
        if round_no == 1:
            tc = SimpleNamespace(
                index=0,
                id="call_sse_1",
                function=SimpleNamespace(
                    name="dispatch_quiz_generation",
                    arguments=json.dumps(
                        {
                            "title": "流式测试卷",
                            "allocations": [
                                {
                                    "module_id": mod_id,
                                    "module_title": "进程调度",
                                    "single_choice": 1,
                                    "focus": "时间片轮转",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            return _async_iter([_make_stream_chunk(tool_calls=[tc])])
        return _async_iter(
            [
                _make_stream_chunk(content="已为你派发 **1 道进程调度题**"),
                _make_stream_chunk(content="，请查收。"),
            ]
        )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_create)),
        close=AsyncMock(),
    )
    gen_q = GeneratedQuestion(
        question_type="single_choice",
        stem="时间片轮转主要适用于哪类系统？",
        options=["A. 批处理", "B. 分时系统", "C. 嵌入式", "D. 离线"],
        correct_answer="B",
        answer_hint="分时系统",
        source_chunk_ids=["C1"],
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        with (
            patch("doc2drill.llm_client.AsyncOpenAI", return_value=fake_client),
            patch(
                "api.quiz_service.generate_module_questions",
                new=AsyncMock(return_value=[gen_q]),
            ),
        ):
            bad_res = await ac.post(
                f"/api/conversations/{conv_id}/chat/stream",
                json={"message": "看图", "images": ["invalid-url"]},
            )
            assert bad_res.status_code in (400, 422)

            stream_res = await ac.post(
                f"/api/conversations/{conv_id}/chat/stream",
                json={"message": "出1道进程调度题"},
            )
            assert stream_res.status_code == 200
            frames = _parse_sse_payload(stream_res.text)
            if _background_tasks:
                await asyncio.gather(*list(_background_tasks))

        evt_names = [name for name, _ in frames]
        assert evt_names == ["tool_start", "tool_end", "delta", "delta", "done"]
        assert frames[0][1]["label"] == "派发出题子 Agent"
        assert frames[1][1]["ok"] is True
        done_payload = frames[-1][1]
        assistant_msg = done_payload["assistant_message"]  # type: ignore[index]
        assert assistant_msg["message_type"] == "quiz_card"
        assert len(assistant_msg["tool_trace"]) == 1

        detail_res = await ac.get(f"/api/conversations/{conv_id}/detail")
        assert detail_res.status_code == 200
        msgs = detail_res.json()["messages"]
        assert len(msgs) == 2
        assert len(msgs[1]["tool_trace"]) == 1
        assert msgs[1]["tool_trace"][0]["tool"] == "dispatch_quiz_generation"


@pytest.mark.asyncio
async def test_sse_stream_cancel_leaves_no_partial_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify cancelling an active stream does not persist partial messages."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    set_db_path(tmp_path / "sse_cancel.db")
    await init_db()
    now = utc_now_iso()

    conv_id = str(uuid.uuid4())
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'Cancel', ?, ?)",
            (conv_id, now, now),
        )
        await conn.commit()

    async def _slow_stream():
        yield _make_stream_chunk(content="半截内容")
        await asyncio.sleep(5.0)

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=AsyncMock(return_value=_slow_stream()))
        ),
        close=AsyncMock(),
    )

    from api.chat_agent_service import run_chat_turn

    with patch("doc2drill.llm_client.AsyncOpenAI", return_value=fake_client):
        task = asyncio.create_task(
            run_chat_turn(
                conversation_id=conv_id,
                user_message="请详细讲解",
                recent_messages=[],
                stream_text=True,
            )
        )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert fake_client.close.await_count == 1
    async with get_connection() as conn:
        cnt_row = await (
            await conn.execute(
                "SELECT COUNT(*) AS cnt FROM messages WHERE conversation_id = ?",
                (conv_id,),
            )
        ).fetchone()
    assert int(cnt_row["cnt"]) == 0
