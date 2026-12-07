"""Tests for the tool harness, 6 chat agent tools, and Agent 2 weakness closure."""

import asyncio
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, Field

from src.chat.tools import ChatToolContext, build_chat_tool_registry
from src.core.config import get_project_config
from src.core.database import get_connection, init_db, set_db_path, utc_now_iso
from src.core.llm_client import call_llm_chat_with_tools
from src.core.tooling import ToolRegistry, ToolSpec
from src.main import app
from src.planning.agent import ModuleAllocation, QuizDispatchPlan
from src.quiz.generator import GeneratedQuestion
from src.quiz.service import (
    _background_tasks,
    _execute_pending_batches,
    create_batches_for_plan,
)
from src.review.weakness import build_module_weakness_context


class _EchoArgs(BaseModel):
    query: str = Field(..., min_length=1)
    repeat: int = Field(1, ge=1, le=5)


def test_tool_registry_schema_validation_and_truncation() -> None:
    """Verify Schema export, validation error recovery, and output truncation."""
    registry = ToolRegistry()

    async def _echo_handler(args: _EchoArgs, _ctx: object) -> dict[str, object]:
        return {"ok": True, "text": args.query * args.repeat}

    registry.register(
        ToolSpec(
            name="echo_tool",
            description="Echo text.",
            args_model=_EchoArgs,
            handler=_echo_handler,
            is_mutating=False,
        )
    )
    schemas = registry.to_openai_tools()
    assert len(schemas) == 1
    assert "title" not in schemas[0]["function"]["parameters"]
    assert schemas[0]["function"]["name"] == "echo_tool"

    async def _run() -> None:
        out_unknown, ok_unknown = await registry.execute("missing", "{}", None)
        assert ok_unknown is False
        assert "未知工具" in out_unknown

        out_bad_json, ok_bad_json = await registry.execute("echo_tool", "{bad", None)
        assert ok_bad_json is False
        assert "JSON" in out_bad_json

        out_bad_args, ok_bad_args = await registry.execute(
            "echo_tool", '{"query": ""}', None
        )
        assert ok_bad_args is False
        assert "参数校验失败" in out_bad_args

        out_trunc, ok_trunc = await registry.execute(
            "echo_tool",
            '{"query": "abcdefghij", "repeat": 5}',
            None,
            max_result_chars=25,
        )
        assert ok_trunc is True
        assert "工具返回已截断" in out_trunc

    asyncio.run(_run())


@pytest.mark.asyncio
async def test_call_llm_chat_with_tools_concurrency_convergence_and_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify multi-round tool calls, readonly concurrency, forced convergence, and usage."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    set_db_path(tmp_path / "chat_tools_loop.db")
    await init_db()

    conv_id = "conv-loop-1"
    now = utc_now_iso()
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'T', ?, ?)",
            (conv_id, now, now),
        )
        await conn.commit()

    active_ro = 0
    max_concurrent_ro = 0
    mut_order: list[str] = []

    class _RoArgs(BaseModel):
        tag: str

    class _MutArgs(BaseModel):
        tag: str

    async def _ro_handler(args: _RoArgs, _ctx: object) -> dict[str, object]:
        nonlocal active_ro, max_concurrent_ro
        active_ro += 1
        max_concurrent_ro = max(max_concurrent_ro, active_ro)
        await asyncio.sleep(0.02)
        active_ro -= 1
        return {"ok": True, "tag": args.tag}

    async def _mut_handler(args: _MutArgs, _ctx: object) -> dict[str, object]:
        mut_order.append(f"start:{args.tag}")
        await asyncio.sleep(0.01)
        mut_order.append(f"end:{args.tag}")
        return {"ok": True, "tag": args.tag}

    registry = ToolRegistry()
    registry.register(
        ToolSpec("ro_tool", "ro", _RoArgs, _ro_handler, is_mutating=False)
    )
    registry.register(
        ToolSpec("mut_tool", "mut", _MutArgs, _mut_handler, is_mutating=True)
    )

    def _tc(tc_id: str, name: str, tag: str) -> SimpleNamespace:
        return SimpleNamespace(
            id=tc_id,
            function=SimpleNamespace(name=name, arguments=json.dumps({"tag": tag})),
        )

    def _resp(
        content: str, tool_calls: list[SimpleNamespace] | None = None
    ) -> SimpleNamespace:
        usage = SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=30,
            prompt_tokens_details=SimpleNamespace(cached_tokens=40),
        )
        msg = SimpleNamespace(content=content, tool_calls=tool_calls)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=usage)

    responses = [
        _resp("", [_tc("1", "ro_tool", "a"), _tc("2", "ro_tool", "b")]),
        _resp("", [_tc("3", "mut_tool", "m1"), _tc("4", "mut_tool", "m2")]),
        _resp("<think>内部思考</think>\n### 总结\n- **核心结论**已完成。"),
    ]
    create_calls: list[dict[str, object]] = []

    async def _fake_create(**kwargs: object) -> SimpleNamespace:
        create_calls.append(kwargs)
        return responses[len(create_calls) - 1]

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_create)),
        close=AsyncMock(),
    )

    with patch("src.core.llm_client.AsyncOpenAI", return_value=fake_client):
        res = await call_llm_chat_with_tools(
            "sys",
            "usr",
            registry=registry,
            tool_context=None,
            max_tool_rounds=2,
            usage_context={"conversation_id": conv_id},
        )

    assert res.used_tools is True
    assert max_concurrent_ro == 2
    assert mut_order == ["start:m1", "end:m1", "start:m2", "end:m2"]
    assert "tools" not in create_calls[2]
    assert "<think>" not in res.reply
    assert "**核心结论**" in res.reply
    assert len(res.tool_calls_log) == 4

    async with get_connection() as conn:
        row = await (
            await conn.execute(
                "SELECT COUNT(*) AS cnt, SUM(input_tokens) AS inp FROM llm_usage_logs WHERE conversation_id = ?",
                (conv_id,),
            )
        ).fetchone()
    assert int(row["cnt"]) == 3
    assert int(row["inp"]) == 300


@pytest.mark.asyncio
async def test_six_chat_tools_isolation_and_guards(tmp_path: Path) -> None:
    """Verify all 6 chat tools enforce conversation isolation, guards, and queries."""
    set_db_path(tmp_path / "six_tools.db")
    await init_db()
    now = utc_now_iso()

    conv1, conv2 = "conv-t1", "conv-t2"
    doc1, doc2 = "doc-t1", "doc-t2"
    mod1, mod2 = "mod-t1", "mod-t2"
    chunk1, chunk2 = "chk-t1", "chk-t2"
    qs1, q1, att1 = "qs-t1", "q-t1", "att-t1"

    async with get_connection() as conn:
        for cid in (conv1, conv2):
            await conn.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'T', ?, ?)",
                (cid, now, now),
            )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'os.md', 'study_material', '进程调度时间片轮转', 9, ?)",
            (doc1, conv1, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'secret.md', 'study_material', '其他会话机密', 6, ?)",
            (doc2, conv2, now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at) VALUES (?, ?, ?, 0, '第一章', '进程调度时间片轮转算法详解', '时间片', 13, ?)",
            (chunk1, doc1, conv1, now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at) VALUES (?, ?, ?, 0, '机密', '其他会话机密原文', '机密', 8, ?)",
            (chunk2, doc2, conv2, now),
        )
        await conn.execute(
            "INSERT INTO knowledge_modules (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at) VALUES (?, ?, '进程管理', '调度', ?, ?, 0, ?)",
            (mod1, conv1, json.dumps([doc1]), json.dumps([chunk1]), now),
        )
        await conn.execute(
            "INSERT INTO knowledge_modules (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at) VALUES (?, ?, '机密模块', '机密', ?, ?, 0, ?)",
            (mod2, conv2, json.dumps([doc2]), json.dumps([chunk2]), now),
        )
        await conn.execute(
            "INSERT INTO quiz_sets (id, conversation_id, title, total_count, completed_batches, total_batches, status, created_at) VALUES (?, ?, '一测', 1, 1, 1, 'ready', ?)",
            (qs1, conv1, now),
        )
        await conn.execute(
            "INSERT INTO questions (id, quiz_set_id, module_id, module_title, question_type, stem, options, correct_answer, answer_hint, source_chunk_ids, sort_order) VALUES (?, ?, ?, '进程管理', 'short_answer', '说明时间片大小的影响', NULL, '太小增加切换开销', '切换开销与响应时间', ?, 0)",
            (q1, qs1, mod1, json.dumps([chunk1])),
        )
        await conn.execute(
            "INSERT INTO question_attempts (id, question_id, quiz_set_id, user_answer, grading_status, verdict, score, missed_points, graded_at) VALUES (?, ?, ?, '\"不知道\"', 'graded', 'incorrect', 0, ?, ?)",
            (att1, q1, qs1, json.dumps(["上下文切换开销"]), now),
        )
        await conn.commit()

    registry = build_chat_tool_registry()
    ctx = ChatToolContext(conversation_id=conv1, planning_status="idle")

    # 1. search_study_materials
    s_raw, s_ok = await registry.execute(
        "search_study_materials",
        json.dumps({"query": "时间片", "module_id": mod1}),
        ctx,
    )
    assert s_ok is True
    assert "时间片轮转算法详解" in s_raw
    assert "机密" not in s_raw

    _, cross_ok = await registry.execute(
        "search_study_materials", json.dumps({"module_id": mod2}), ctx
    )
    assert cross_ok is False

    # 2. get_weakness_and_wrong_questions
    w_raw, w_ok = await registry.execute("get_weakness_and_wrong_questions", "{}", ctx)
    w_data = json.loads(w_raw)
    assert w_ok is True
    assert len(w_data["wrong_questions"]) == 1
    assert w_data["wrong_questions"][0]["missed_points"] == ["上下文切换开销"]

    # 3. get_quiz_set_detail
    q_raw, q_ok = await registry.execute(
        "get_quiz_set_detail", json.dumps({"quiz_set_id": qs1}), ctx
    )
    q_data = json.loads(q_raw)
    assert q_ok is True
    assert q_data["questions"][0]["number"] == 1
    assert q_data["questions"][0]["verdict"] == "incorrect"

    # 4. dispatch_quiz_generation guards & success
    planning_ctx = ChatToolContext(conversation_id=conv1, planning_status="planning")
    _, p_ok = await registry.execute(
        "dispatch_quiz_generation",
        json.dumps(
            {
                "title": "T",
                "allocations": [
                    {"module_id": mod1, "module_title": "进程管理", "single_choice": 1}
                ],
            }
        ),
        planning_ctx,
    )
    assert p_ok is False

    with patch("src.chat.tools.spawn_quiz_execution") as mock_spawn:
        _, d_ok1 = await registry.execute(
            "dispatch_quiz_generation",
            json.dumps(
                {
                    "title": "强化卷",
                    "adaptive_mode": True,
                    "allocations": [
                        {
                            "module_id": mod1,
                            "module_title": "进程管理",
                            "single_choice": 1,
                            "focus": "上下文切换开销",
                        }
                    ],
                }
            ),
            ctx,
        )
        assert d_ok1 is True
        assert mock_spawn.call_count == 1
        assert ctx.created_quiz_set is not None

        _, d_ok2 = await registry.execute(
            "dispatch_quiz_generation",
            json.dumps(
                {
                    "title": "重复卷",
                    "allocations": [
                        {
                            "module_id": mod1,
                            "module_title": "进程管理",
                            "single_choice": 1,
                        }
                    ],
                }
            ),
            ctx,
        )
        assert d_ok2 is False

    # 5. delete_documents ignores cross-conv doc and cleans up modules when last study doc deleted
    with patch("src.planning.service.spawn_planning", new=AsyncMock(return_value=1)) as sp_del:
        _, del_cross_ok = await registry.execute(
            "delete_documents", json.dumps({"doc_ids": [doc2]}), ctx
        )
        assert del_cross_ok is False
        assert sp_del.await_count == 0

        del_raw, del_ok = await registry.execute(
            "delete_documents", json.dumps({"doc_ids": [doc1]}), ctx
        )
        assert del_ok is True
        assert json.loads(del_raw)["planning_triggered"] is False
        assert sp_del.await_count == 0
        assert ctx.planning_status == "idle"

    # 6. replan_modules blocked when no study_material remains
    _, rp_ok = await registry.execute(
        "replan_modules", '{"custom_instruction": "重排"}', ctx
    )
    assert rp_ok is False


@pytest.mark.asyncio
async def test_agent2_focus_adaptive_context_resume_and_prefix_invariance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify focus/style_notes/is_adaptive persistence, gap-fill, resume, and prompt prefix."""
    monkeypatch.setattr(get_project_config().quiz_generation, "enable_reviewer", False)
    monkeypatch.setattr(get_project_config().quiz_generation, "batch_size", 2)
    set_db_path(tmp_path / "agent2_closure.db")
    await init_db()
    now = utc_now_iso()

    conv_id, doc_id = "conv-a2", "doc-a2"
    old_mod, new_mod = "mod-old", "mod-new"
    c1, c2 = "chk-1", "chk-2"
    old_qs, old_q, old_att = "qs-old", "q-old", "att-old"

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'T', ?, ?)",
            (conv_id, now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'net.md', 'study_material', 'abc', 3, ?)",
            (doc_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at) VALUES (?, ?, ?, 0, '第1节', '普通概念正文', '普通', 6, ?)",
            (c1, doc_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at) VALUES (?, ?, ?, 1, '第2节', '拥塞窗口慢开始阈值变化规律', '拥塞控制', 14, ?)",
            (c2, doc_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO knowledge_modules (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at) VALUES (?, ?, '传输层新模块', 'TCP拥塞', ?, ?, 0, ?)",
            (new_mod, conv_id, json.dumps([doc_id]), json.dumps([c1, c2]), now),
        )
        # Historical wrong question references old_mod, mapped to new_mod via chunk c2!
        await conn.execute(
            "INSERT INTO quiz_sets (id, conversation_id, title, total_count, completed_batches, total_batches, status, created_at) VALUES (?, ?, '历史卷', 1, 1, 1, 'ready', ?)",
            (old_qs, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO questions (id, quiz_set_id, module_id, module_title, question_type, stem, options, correct_answer, answer_hint, source_chunk_ids, sort_order) VALUES (?, ?, ?, '已废弃模块名', 'single_choice', '慢开始门限如何更新？', ?, '减半', '拥塞发生时 ssthresh 减半', ?, 0)",
            (old_q, old_qs, old_mod, json.dumps(["A. 减半", "B. 不变", "C. 清零", "D. 翻倍"]), json.dumps([c2])),
        )
        await conn.execute(
            "INSERT INTO question_attempts (id, question_id, quiz_set_id, user_answer, grading_status, verdict, score, missed_points, graded_at) VALUES (?, ?, ?, '\"B\"', 'graded', 'incorrect', 0, ?, ?)",
            (old_att, old_q, old_qs, json.dumps(["ssthresh 减半规则"]), now),
        )
        await conn.commit()

    mod_ctx = await build_module_weakness_context(conv_id)
    assert new_mod in mod_ctx
    assert mod_ctx[new_mod]["weak_chunk_counts"][c2] == 1

    new_qs = "qs-adaptive"
    plan = QuizDispatchPlan(
        title="自适应测试",
        style_notes="偏重计算推导",
        adaptive_mode=True,
        allocations=[
            ModuleAllocation(
                module_id=new_mod,
                module_title="传输层新模块",
                single_choice=3,
                focus="重点考查 ssthresh 更新",
            )
        ],
    )
    async with get_connection() as conn:
        await conn.execute(
            """
            INSERT INTO quiz_sets
            (id, conversation_id, title, total_count, completed_batches, total_batches,
             style_notes, is_adaptive, status, created_at)
            VALUES (?, ?, ?, 3, 0, 0, ?, 1, 'generating', ?)
            """,
            (new_qs, conv_id, plan.title, plan.style_notes, now),
        )
        await conn.commit()

    total_batches = await create_batches_for_plan(new_qs, plan)
    assert total_batches == 2

    captured_prompts: list[tuple[str, str]] = []
    call_idx = 0

    async def _fake_structured(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        nonlocal call_idx
        call_idx += 1
        captured_prompts.append((system_prompt, user_prompt))
        if call_idx == 1:
            # First question duplicates old_q stem to trigger gap-fill batch.
            return SimpleNamespace(
                questions=[
                    GeneratedQuestion(
                        question_type="single_choice",
                        stem="慢开始门限如何更新？",
                        options=["A. 减半", "B. 不变", "C. 清零", "D. 翻倍"],
                        correct_answer="A",
                        answer_hint="减半",
                        source_chunk_ids=["C2"],
                    ),
                    GeneratedQuestion(
                        question_type="single_choice",
                        stem="当发生超时重传时 cwnd 应重置为多少？",
                        options=["A. 1", "B. 2", "C. 4", "D. 8"],
                        correct_answer="A",
                        answer_hint="重置为 1 MSS",
                        source_chunk_ids=["C2"],
                    ),
                ]
            )
        distinct_stems = [
            "若当前 cwnd=16 发生三次冗余 ACK，新门限是多少？",
            "快速恢复完成后，拥塞窗口进入何种增长模式？",
            "慢开始阶段每收到一个确认报文段窗口如何变化？",
        ]
        return SimpleNamespace(
            questions=[
                GeneratedQuestion(
                    question_type="single_choice",
                    stem=distinct_stems[(call_idx - 2) % len(distinct_stems)],
                    options=["A. 8", "B. 16", "C. 4", "D. 1"],
                    correct_answer="A",
                    answer_hint="cwnd 减半为 8",
                    source_chunk_ids=["C2"],
                )
            ]
        )

    with patch("src.quiz.generator.call_llm_structured", side_effect=_fake_structured):
        # Simulate resume execution reading style_notes from SQLite.
        await _execute_pending_batches(new_qs, conv_id)

    assert len(captured_prompts) == 3  # 2 initial batches + 1 gap-fill batch
    # Prompt caching: system_prompt must remain byte-for-byte identical across all batches.
    assert captured_prompts[0][0] == captured_prompts[1][0] == captured_prompts[2][0]
    for _, up in captured_prompts:
        assert "模块侧重：重点考查 ssthresh 更新" in up
        assert "整体风格：偏重计算推导" in up
        assert "ssthresh 减半规则" in up
        assert "历史高频错题切片" in up


@pytest.mark.asyncio
async def test_e2e_chat_multistep_weakness_to_quiz_via_openai_mock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify full POST /chat -> get_weakness -> dispatch_quiz_generation -> quiz_card flow."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    monkeypatch.setattr(get_project_config().quiz_generation, "enable_reviewer", False)
    set_db_path(tmp_path / "e2e_chat_tools.db")
    await init_db()
    now = utc_now_iso()

    conv_id = str(uuid.uuid4())
    doc_id = str(uuid.uuid4())
    mod_id = str(uuid.uuid4())
    chunk_id = str(uuid.uuid4())
    qs_old = str(uuid.uuid4())
    q_old = str(uuid.uuid4())
    att_old = str(uuid.uuid4())

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'E2E', ?, ?)",
            (conv_id, now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'tcp.md', 'study_material', 'TCP 拥塞控制', 8, ?)",
            (doc_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at) VALUES (?, ?, ?, 0, '拥塞控制', '快恢复阶段 cwnd 减半后线性增长。', '快恢复', 18, ?)",
            (chunk_id, doc_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO knowledge_modules (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at) VALUES (?, ?, '拥塞控制', 'TCP 拥塞', ?, ?, 0, ?)",
            (mod_id, conv_id, json.dumps([doc_id]), json.dumps([chunk_id]), now),
        )
        await conn.execute(
            "INSERT INTO quiz_sets (id, conversation_id, title, total_count, completed_batches, total_batches, status, created_at) VALUES (?, ?, '旧卷', 1, 1, 1, 'ready', ?)",
            (qs_old, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO questions (id, quiz_set_id, module_id, module_title, question_type, stem, options, correct_answer, answer_hint, source_chunk_ids, sort_order) VALUES (?, ?, ?, '拥塞控制', 'single_choice', '快恢复阶段拥塞窗口如何变化？', ?, 'B', '减半后线性增长', ?, 0)",
            (q_old, qs_old, mod_id, json.dumps(["A. 清零", "B. 减半后线性增长", "C. 翻倍", "D. 保持不变"]), json.dumps([chunk_id])),
        )
        await conn.execute(
            "INSERT INTO question_attempts (id, question_id, quiz_set_id, user_answer, grading_status, verdict, score, missed_points, graded_at) VALUES (?, ?, ?, '\"A\"', 'graded', 'incorrect', 0, ?, ?)",
            (att_old, q_old, qs_old, json.dumps(["快恢复阶段线性增长"]), now),
        )
        await conn.commit()

    turn_calls = 0

    async def _fake_openai_create(**kwargs: object) -> SimpleNamespace:
        nonlocal turn_calls
        turn_calls += 1
        usage = SimpleNamespace(
            prompt_tokens=120,
            completion_tokens=40,
            prompt_tokens_details=SimpleNamespace(cached_tokens=20),
        )
        if turn_calls == 1:
            tc = SimpleNamespace(
                id="call-weak-1",
                function=SimpleNamespace(
                    name="get_weakness_and_wrong_questions", arguments="{}"
                ),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))],
                usage=usage,
            )
        if turn_calls == 2:
            plan_args = {
                "title": "拥塞控制自适应巩固卷",
                "style_notes": "变式巩固",
                "adaptive_mode": True,
                "allocations": [
                    {
                        "module_id": mod_id,
                        "module_title": "拥塞控制",
                        "single_choice": 1,
                        "focus": "快恢复阶段线性增长",
                    }
                ],
            }
            tc = SimpleNamespace(
                id="call-disp-2",
                function=SimpleNamespace(
                    name="dispatch_quiz_generation",
                    arguments=json.dumps(plan_args, ensure_ascii=False),
                ),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))],
                usage=usage,
            )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="已结合你的薄弱点生成 **1 道拥塞控制变式题**，请点击下方题卡作答。",
                        tool_calls=None,
                    )
                )
            ],
            usage=usage,
        )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_fake_openai_create)),
        close=AsyncMock(),
    )
    gen_q = GeneratedQuestion(
        question_type="single_choice",
        stem="收到 3 个重复 ACK 进入快恢复后，窗口随后如何演化？",
        options=["A. 指数增长", "B. 线性加 1 增长", "C. 归零", "D. 保持常数"],
        correct_answer="B",
        answer_hint="线性加 1 增长",
        source_chunk_ids=["C1"],
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        with (
            patch("src.core.llm_client.AsyncOpenAI", return_value=fake_client),
            patch(
                "src.quiz.service.generate_module_questions",
                new=AsyncMock(return_value=[gen_q]),
            ),
        ):
            res = await ac.post(
                f"/api/conversations/{conv_id}/chat",
                json={"message": "针对我最近的错题出1道强化变式题"},
            )
            assert res.status_code == 200
            payload = res.json()
            assert payload["assistant_message"]["message_type"] == "quiz_card"
            assert "**1 道拥塞控制变式题**" in payload["assistant_message"]["content"]
            assert payload["quiz_set"]["title"] == "拥塞控制自适应巩固卷"
            if _background_tasks:
                await asyncio.gather(*list(_background_tasks))

    assert turn_calls == 3
