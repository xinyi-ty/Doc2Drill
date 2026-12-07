"""Part A integration and unit tests for DOC2Drill backend."""

import asyncio
import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from api.main import app
from api.planning_service import _planning_tasks
from api.quiz_service import _background_tasks
from doc2drill.agents.generator import GeneratedQuestion
from doc2drill.agents.grader import GradingOutput
from doc2drill.agents.planner import (
    ChunkSummaryOutput,
    ModuleAllocation,
    ModulePlanOutput,
    PlannedModule,
    QuizDispatchPlan,
)
from doc2drill.config import get_project_config
from doc2drill.database import get_connection, init_db, set_db_path, utc_now_iso
from doc2drill.llm_client import ChatAgentRunResult


@pytest.fixture()
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide an isolated SQLite DB and AsyncClient for each test."""
    monkeypatch.setattr(get_project_config().quiz_generation, "enable_reviewer", False)
    db_file = tmp_path / "test_doc2drill.db"
    set_db_path(db_file)
    await init_db()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_settings_mask_api_key(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ensure GET /api/settings reads .env and never exposes the raw API key."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-secret-1234567890")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")

    get_res = await client.get("/api/settings")
    assert get_res.status_code == 200
    body = get_res.json()
    assert body["has_api_key"] is True
    assert "1234567890" not in body["api_key_preview"]
    assert body["api_key_preview"].endswith("7890")
    assert "sk-secret-1234567890" not in get_res.text


async def test_document_upload_limits_and_replan(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify 10,000-char cap, extension check, upload, and manual deletion."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    conv_res = await client.post("/api/conversations", json={"title": "OS 学习"})
    conv_id = conv_res.json()["id"]

    # Reject unsupported file extensions.
    bad_file = await client.post(
        f"/api/conversations/{conv_id}/documents",
        files={"file": ("program.exe", b"hello", "application/octet-stream")},
    )
    assert bad_file.status_code == 400

    # Reject oversized content (>250,000 chars).
    oversized = await client.post(
        f"/api/conversations/{conv_id}/documents",
        data={"filename": "big.md", "content": "a" * 250_001},
    )
    assert oversized.status_code == 400

    async def _mock_planner(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        if schema_model is ChunkSummaryOutput:
            return ChunkSummaryOutput(summary="进程与内存管理摘要")
        return ModulePlanOutput(
            modules=[
                PlannedModule(title="进程管理", summary="进程与线程调度", source_doc_ids=[]),
                PlannedModule(title="内存管理", summary="分页与分段", source_doc_ids=[]),
            ]
        )

    with patch(
        "doc2drill.agents.planner.call_llm_structured",
        side_effect=_mock_planner,
    ):
        up_res = await client.post(
            f"/api/conversations/{conv_id}/documents",
            files={"file": ("os.md", "进程调度与虚拟内存".encode("utf-8"), "text/markdown")},
        )
        assert up_res.status_code == 200
        data = up_res.json()
        assert data["planning_status"] == "planning"
        assert len(data["documents"]) == 1
        doc_id = data["documents"][0]["id"]
        if _planning_tasks:
            await asyncio.gather(*list(_planning_tasks))

    detail_res = await client.get(f"/api/conversations/{conv_id}/detail")
    assert detail_res.json()["conversation"]["planning_status"] == "ready"
    assert len(detail_res.json()["modules"]) == 2

    # Deleting the only document clears modules without needing an LLM call.
    del_res = await client.delete(f"/api/conversations/{conv_id}/documents/{doc_id}")
    assert del_res.status_code == 200
    assert del_res.json()["documents"] == []
    assert del_res.json()["modules"] == []


async def test_chat_quiz_generation_and_async_grading(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify end-to-end quiz dispatch, non-blocking submit, and worker grading."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    conv_res = await client.post("/api/conversations", json={})
    conv_id = conv_res.json()["id"]

    async def _mock_planner(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        if schema_model is ChunkSummaryOutput:
            return ChunkSummaryOutput(summary="TCP 握手摘要")
        return ModulePlanOutput(
            modules=[PlannedModule(title="基础概念", summary="核心定义", source_doc_ids=[])]
        )

    with patch(
        "doc2drill.agents.planner.call_llm_structured",
        side_effect=_mock_planner,
    ):
        up_res = await client.post(
            f"/api/conversations/{conv_id}/documents",
            data={"filename": "notes.md", "content": "TCP 三次握手用于建立可靠连接。"},
        )
        assert up_res.status_code == 200
        if _planning_tasks:
            await asyncio.gather(*list(_planning_tasks))

    detail_res = await client.get(f"/api/conversations/{conv_id}/detail")
    module_id = detail_res.json()["modules"][0]["id"]

    quiz_plan = QuizDispatchPlan(
        title="TCP 基础小测",
        allocations=[
            ModuleAllocation(
                module_id=module_id,
                module_title="基础概念",
                single_choice=1,
                short_answer=1,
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
        return ChatAgentRunResult(
            reply="好的，已为你安排生成 2 道基础测试题。", used_tools=True
        )
    generated_questions = [
        GeneratedQuestion(
            question_type="single_choice",
            stem="TCP 建立连接需要几次握手？",
            options=["A. 1", "B. 2", "C. 3", "D. 4"],
            correct_answer="C",
            answer_hint="三次握手建立连接",
        ),
        GeneratedQuestion(
            question_type="short_answer",
            stem="简述 TCP 三次握手的作用。",
            options=None,
            correct_answer="同步序列号并确认双方收发能力正常",
            answer_hint="1. 同步初始序列号 2. 确认双方收发能力",
        ),
    ]

    with (
        patch(
            "api.chat_agent_service.call_llm_chat_with_tools",
            side_effect=_fake_chat,
        ),
        patch(
            "api.quiz_service.generate_module_questions",
            new=AsyncMock(return_value=generated_questions),
        ),
    ):
        chat_res = await client.post(
            f"/api/conversations/{conv_id}/chat",
            json={"message": "帮我出2道题"},
        )
        assert chat_res.status_code == 200
        quiz_set_id = chat_res.json()["quiz_set"]["id"]
        # Wait for the spawned quiz generation background task deterministically.
        if _background_tasks:
            await asyncio.gather(*list(_background_tasks))

    qs_res = await client.get(f"/api/quiz-sets/{quiz_set_id}")
    assert qs_res.status_code == 200
    qs_data = qs_res.json()
    assert qs_data["quiz_set"]["status"] == "ready"
    assert len(qs_data["questions"]) == 2
    choice_q_id = qs_data["questions"][0]["id"]
    short_q_id = qs_data["questions"][1]["id"]

    # Correct choice grades locally with 0 API delay.
    choice_sub = await client.post(
        f"/api/quiz-sets/{quiz_set_id}/questions/{choice_q_id}/submit",
        json={"user_answer": "C"},
    )
    assert choice_sub.status_code == 200
    assert choice_sub.json()["grading_status"] == "graded"
    assert choice_sub.json()["verdict"] == "correct"

    # Short-answer submission returns queued immediately for async worker grading.
    sub_res = await client.post(
        f"/api/quiz-sets/{quiz_set_id}/questions/{short_q_id}/submit",
        json={"user_answer": "同步序列号并确认收发能力"},
    )
    assert sub_res.status_code == 200
    assert sub_res.json()["grading_status"] == "queued"

    # Run one grading worker step with mocked Agent 3.
    from api.grading_worker import GradingWorker

    worker = GradingWorker()
    with patch(
        "api.grading_worker.grade_attempt",
        new=AsyncMock(
            return_value=GradingOutput(
                verdict="correct", score=100, explanation="回答正确，要点完整。"
            )
        ),
    ):
        processed = await worker._process_next_job()
        assert processed is True

    qs_after = await client.get(f"/api/quiz-sets/{quiz_set_id}")
    attempt = qs_after.json()["questions"][1]["attempt"]
    assert attempt["grading_status"] == "graded"
    assert attempt["verdict"] == "correct"
    assert attempt["score"] == 100


async def test_startup_recovery_resets_interrupted_tasks(tmp_path: Path) -> None:
    """Verify init_db recovers interrupted grading jobs and generating quiz sets."""
    db_file = tmp_path / "recovery.db"
    set_db_path(db_file)
    await init_db()

    now = utc_now_iso()
    conv_id = str(uuid.uuid4())
    qs_id = str(uuid.uuid4())
    q_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'T', ?, ?)",
            (conv_id, now, now),
        )
        await conn.execute(
            "INSERT INTO quiz_sets (id, conversation_id, title, total_count, status, created_at) VALUES (?, ?, 'Q', 1, 'generating', ?)",
            (qs_id, conv_id, now),
        )
        await conn.execute(
            "INSERT INTO questions (id, quiz_set_id, module_title, question_type, stem, correct_answer, answer_hint, sort_order) VALUES (?, ?, 'M', 'short_answer', 'S', ?, 'H', 0)",
            (q_id, qs_id, json.dumps("A")),
        )
        await conn.execute(
            "INSERT INTO question_attempts (id, question_id, quiz_set_id, grading_status) VALUES (?, ?, ?, 'grading')",
            (attempt_id, q_id, qs_id),
        )
        await conn.execute(
            "INSERT INTO grading_jobs (id, attempt_id, question_id, status, retry_count, created_at, updated_at) VALUES (?, ?, ?, 'running', 0, ?, ?)",
            (job_id, attempt_id, q_id, now, now),
        )
        await conn.commit()

    await init_db()

    async with get_connection() as conn:
        qs_row = await (await conn.execute("SELECT status FROM quiz_sets WHERE id = ?", (qs_id,))).fetchone()
        att_row = await (await conn.execute("SELECT grading_status FROM question_attempts WHERE id = ?", (attempt_id,))).fetchone()
        job_row = await (await conn.execute("SELECT status FROM grading_jobs WHERE id = ?", (job_id,))).fetchone()

    assert qs_row is not None
    assert att_row is not None
    assert job_row is not None
    assert qs_row["status"] == "partial_failed"
    assert att_row["grading_status"] == "queued"
    assert job_row["status"] == "queued"


async def test_batch_delete_documents_triggers_single_replan(client, tmp_path: Path) -> None:
    """Verify batch deleting multiple documents triggers at most one background replan."""
    res = await client.post("/api/conversations", json={"title": "Batch Delete"})
    assert res.status_code == 200
    conv_id = res.json()["id"]

    now = utc_now_iso()
    doc_ids = [str(uuid.uuid4()) for _ in range(3)]
    async with get_connection() as conn:
        for idx, doc_id in enumerate(doc_ids):
            await conn.execute(
                """
                INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at)
                VALUES (?, ?, ?, 'study_material', 'hello', 5, ?)
                """,
                (doc_id, conv_id, f"doc_{idx}.md", now),
            )
        await conn.commit()

    with patch("api.routers.conversations.spawn_planning", new=AsyncMock()) as mock_spawn:
        del_partial = await client.post(
            f"/api/conversations/{conv_id}/documents/batch-delete",
            json={"doc_ids": doc_ids[:2]},
        )
        assert del_partial.status_code == 200
        body = del_partial.json()
        assert len(body["documents"]) == 1
        assert body["documents"][0]["id"] == doc_ids[2]
        assert body["planning_status"] == "planning"
        assert mock_spawn.await_count == 1
        mock_spawn.assert_awaited_once_with(conv_id, plan_study=True, plan_ref=False)

    with patch("api.routers.conversations.spawn_planning", new=AsyncMock()) as mock_spawn_zero:
        del_last = await client.post(
            f"/api/conversations/{conv_id}/documents/batch-delete",
            json={"doc_ids": [doc_ids[2]]},
        )
        assert del_last.status_code == 200
        body_last = del_last.json()
        assert len(body_last["documents"]) == 0
        assert body_last["planning_status"] == "idle"
        assert mock_spawn_zero.await_count == 0
