"""Part D tests for Generator-Critic review loop, Tool Use grading, and weakness profile."""

import asyncio
import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from api.grading_worker import GradingWorker
from api.main import app
from api.planning_service import _planning_tasks
from api.quiz_service import _background_tasks
from doc2drill.agents.generator import GeneratedQuestion
from doc2drill.agents.grader import GradingOutput, SourceCitation, _execute_chunk_search
from doc2drill.agents.planner import (
    ChunkSummaryOutput,
    ModuleAllocation,
    ModulePlanOutput,
    PlannedModule,
    QuizDispatchPlan,
)
from doc2drill.agents.reviewer import ReviewItem
from doc2drill.config import get_project_config
from doc2drill.database import get_connection, init_db, set_db_path, utc_now_iso
from doc2drill.llm_client import ChatAgentRunResult
from doc2drill.weakness import build_weakness_profile, format_weakness_summary


@pytest.fixture()
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide isolated SQLite DB and env config for Part D tests."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    monkeypatch.setattr(get_project_config().quiz_generation, "enable_reviewer", True)
    set_db_path(tmp_path / "test_part_d.db")
    await init_db()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_generator_critic_review_and_rewrite_loop(client: AsyncClient) -> None:
    """Verify Reviewer rejects an out-of-scope question, Agent 2 rewrites it, and logs are persisted."""
    conv_id = (await client.post("/api/conversations", json={"title": "Critic"})).json()["id"]

    async def _mock_planner(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        if schema_model is ChunkSummaryOutput:
            return ChunkSummaryOutput(summary="TCP 握手与拥塞控制")
        return ModulePlanOutput(
            modules=[PlannedModule(title="传输层", summary="TCP 机制", source_chunk_ids=[], source_doc_ids=[])]
        )

    with patch("doc2drill.agents.planner.call_llm_structured", side_effect=_mock_planner):
        await client.post(
            f"/api/conversations/{conv_id}/documents",
            data={"filename": "tcp.md", "content": "TCP 三次握手用于同步序列号并确认双方收发能力。"},
        )
        if _planning_tasks:
            await asyncio.gather(*list(_planning_tasks))

    detail = (await client.get(f"/api/conversations/{conv_id}/detail")).json()
    module_id = detail["modules"][0]["id"]

    quiz_plan = QuizDispatchPlan(
        title="质检测试卷",
        allocations=[
            ModuleAllocation(
                module_id=module_id, module_title="传输层", single_choice=2
            )
        ],
    )

    async def _fake_chat(system_prompt: str, user_prompt: str, **kwargs):
        registry = kwargs["registry"]
        tool_ctx = kwargs["tool_context"]
        _, ok = await registry.execute(
            "dispatch_quiz_generation",
            json.dumps(quiz_plan.model_dump(), ensure_ascii=False),
            tool_ctx,
        )
        assert ok is True
        return ChatAgentRunResult(reply="已调度质检闭环出题。", used_tools=True)

    initial_questions = [
        GeneratedQuestion(
            question_type="single_choice",
            stem="TCP 三次握手的核心作用是？",
            options=["A. 同步序列号", "B. 压缩载荷", "C. 加密数据", "D. 分配 IP"],
            correct_answer="A",
            answer_hint="同步序列号与确认收发能力",
        ),
        GeneratedQuestion(
            question_type="single_choice",
            stem="超纲题：QUIC 0-RTT 握手细节是？",
            options=["A. 1", "B. 2", "C. 3", "D. 4"],
            correct_answer="A",
            answer_hint="超纲",
        ),
    ]
    rewritten_question = [
        GeneratedQuestion(
            question_type="single_choice",
            stem="关于 TCP 建连时的收发能力确认，下列哪项正确？",
            options=["A. 只需一次握手", "B. 三次握手确认双方收发能力", "C. 使用 UDP", "D. 不需要序列号"],
            correct_answer="B",
            answer_hint="三次握手确认收发能力",
        )
    ]

    review_calls = {"n": 0}

    async def _mock_review(**kwargs):
        review_calls["n"] += 1
        if review_calls["n"] == 1:
            return [
                ReviewItem(index=0, passed=True, rejection_reason=""),
                ReviewItem(index=1, passed=False, rejection_reason="超纲：原文未提及 QUIC 协议"),
            ]
        return [ReviewItem(index=0, passed=True, rejection_reason="")]

    with (
        patch(
            "api.chat_agent_service.call_llm_chat_with_tools",
            side_effect=_fake_chat,
        ),
        patch("api.quiz_service.generate_module_questions", new=AsyncMock(return_value=initial_questions)),
        patch("api.quiz_service.review_batch_questions", side_effect=_mock_review),
        patch("api.quiz_service.rewrite_rejected_questions", new=AsyncMock(return_value=rewritten_question)),
    ):
        chat_res = await client.post(
            f"/api/conversations/{conv_id}/chat",
            json={"message": "出2道题"},
        )
        assert chat_res.status_code == 200
        qs_id = chat_res.json()["quiz_set"]["id"]
        if _background_tasks:
            await asyncio.gather(*list(_background_tasks))

    logs_res = await client.get(f"/api/quiz-sets/{qs_id}/review-logs")
    assert logs_res.status_code == 200
    logs_data = logs_res.json()
    assert logs_data["rejected_count"] == 1
    assert logs_data["discarded_count"] == 0
    assert any(log["action_taken"] == "rewritten" for log in logs_data["logs"])
    assert any(log["action_taken"] == "accepted" for log in logs_data["logs"])

    qs_detail = (await client.get(f"/api/quiz-sets/{qs_id}")).json()
    assert len(qs_detail["questions"]) == 2
    assert any("收发能力" in q["stem"] for q in qs_detail["questions"])


async def test_agent3_tool_use_citations_and_weakness_profile(client: AsyncClient) -> None:
    """Verify Agent 3 tool lookup persistence, citations, and adaptive weakness profile."""
    conv_id = (await client.post("/api/conversations", json={"title": "ToolAndWeakness"})).json()["id"]
    now = utc_now_iso()
    doc_id = str(uuid.uuid4())
    mod_weak_id = str(uuid.uuid4())
    mod_strong_id = str(uuid.uuid4())
    qs_id = str(uuid.uuid4())
    q_short_id = str(uuid.uuid4())

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'os.md', 'study_material', 'Belady 异常仅在 FIFO 页面置换算法中发生。', 26, ?)",
            (doc_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at) VALUES (?, ?, ?, 0, '内存管理', 'Belady 异常仅在 FIFO 页面置换算法中发生，LRU 不会出现该现象。', '页面置换', 35, ?)",
            (str(uuid.uuid4()), doc_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO knowledge_modules (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at) VALUES (?, ?, '内存管理', '页面置换', ?, '[]', 0, ?)",
            (mod_weak_id, conv_id, json.dumps([doc_id]), now),
        )
        await conn.execute(
            "INSERT INTO knowledge_modules (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at) VALUES (?, ?, '进程调度', 'CFS 调度', ?, '[]', 1, ?)",
            (mod_strong_id, conv_id, json.dumps([doc_id]), now),
        )
        await conn.execute(
            "INSERT INTO quiz_sets (id, conversation_id, title, total_count, completed_batches, total_batches, status, created_at) VALUES (?, ?, '自适应测试', 4, 1, 1, 'ready', ?)",
            (qs_id, conv_id, now),
        )
        # 1 short-answer question in 内存管理
        await conn.execute(
            "INSERT INTO questions (id, quiz_set_id, module_id, module_title, question_type, stem, options, correct_answer, answer_hint, sort_order) VALUES (?, ?, ?, '内存管理', 'short_answer', '哪类算法会出现 Belady 异常？', NULL, ?, 'FIFO 先进先出', 0)",
            (q_short_id, qs_id, mod_weak_id, json.dumps("FIFO")),
        )
        await conn.execute(
            "INSERT INTO question_attempts (id, question_id, quiz_set_id, grading_status) VALUES (?, ?, ?, 'unanswered')",
            (str(uuid.uuid4()), q_short_id, qs_id),
        )
        # 3 mastered questions in 进程调度
        for idx in range(1, 4):
            qid = str(uuid.uuid4())
            await conn.execute(
                "INSERT INTO questions (id, quiz_set_id, module_id, module_title, question_type, stem, options, correct_answer, answer_hint, sort_order) VALUES (?, ?, ?, '进程调度', 'single_choice', ?, ?, ?, 'CFS', ?)",
                (qid, qs_id, mod_strong_id, f"调度问题 {idx}", json.dumps(["A. 1", "B. 2"]), json.dumps("A"), idx),
            )
            await conn.execute(
                "INSERT INTO question_attempts (id, question_id, quiz_set_id, user_answer, grading_status, verdict, score) VALUES (?, ?, ?, ?, 'graded', 'correct', 100)",
                (str(uuid.uuid4()), qid, qs_id, json.dumps("A")),
            )
        await conn.commit()

    # Verify chunk search tool executor retrieves matching chunk.
    chunk_search_res = await _execute_chunk_search(conv_id, {"query": "Belady 异常 FIFO", "top_k": 2})
    assert "os.md" in chunk_search_res
    assert "Belady" in chunk_search_res

    # Submit short answer and simulate Agent 3 returning tool citations.
    await client.post(
        f"/api/quiz-sets/{qs_id}/questions/{q_short_id}/submit",
        json={"user_answer": "先进先出页面置换可能会出现"},
    )
    worker = GradingWorker()
    with patch(
        "api.grading_worker.grade_attempt",
        new=AsyncMock(
            return_value=GradingOutput(
                verdict="incorrect",
                score=20,
                missed_points=["未明确指出 FIFO 与对比 LRU"],
                explanation="经回查原文，确认为 FIFO 算法。",
                used_tool_lookup=True,
                source_citations=[
                    SourceCitation(
                        filename="os.md",
                        heading_path="内存管理",
                        excerpt="Belady 异常仅在 FIFO 页面置换算法中发生",
                    )
                ],
            )
        ),
    ):
        assert await worker._process_next_job() is True

    qs_detail = (await client.get(f"/api/quiz-sets/{qs_id}")).json()
    att = qs_detail["questions"][0]["attempt"]
    assert att["used_tool_lookup"] is True
    assert att["source_citations"][0]["filename"] == "os.md"

    # Verify weakness profile ranks 内存管理 as weak (1.6x) and 进程调度 as mastered (0.6x).
    prof_res = await client.get(f"/api/conversations/{conv_id}/weakness-profile")
    assert prof_res.status_code == 200
    modules = {m["module_title"]: m for m in prof_res.json()["modules"]}
    assert modules["内存管理"]["mastery_level"] == "weak"
    assert modules["内存管理"]["recommended_weight"] == 1.6
    assert modules["进程调度"]["mastery_level"] == "mastered"
    assert modules["进程调度"]["recommended_weight"] == 0.6

    summary_text = format_weakness_summary(await build_weakness_profile(conv_id))
    assert "内存管理" in summary_text
    assert "未明确指出 FIFO" in summary_text
