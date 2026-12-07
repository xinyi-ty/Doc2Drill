"""Part B tests for chunking, deduplication, reference bank, batching, and resume."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from api.main import app
from api.planning_service import _planning_tasks
from api.quiz_service import _background_tasks
from doc2drill.agents.generator import GeneratedQuestion
from doc2drill.agents.planner import (
    ChunkSummaryOutput,
    ModuleAllocation,
    ModulePlanOutput,
    PlannedModule,
    QuizDispatchPlan,
    ReferenceProfileOutput,
)
from doc2drill.config import get_project_config
from doc2drill.database import init_db, set_db_path
from doc2drill.dedup import find_duplicate_indices, retrieve_top_chunks
from doc2drill.llm_client import ChatAgentRunResult
from doc2drill.parsers import chunk_document


@pytest.fixture()
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide isolated SQLite DB, env config, and AsyncClient."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    monkeypatch.setattr(get_project_config().quiz_generation, "enable_reviewer", False)
    set_db_path(tmp_path / "test_part_b.db")
    await init_db()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def test_chunking_and_dedup_utilities() -> None:
    """Verify heading-aware chunking, similarity dedup, and top-K retrieval."""
    md = "# 第一章\n" + ("TCP 三次握手建立连接。" * 30) + "\n\n# 第二章\n" + ("UDP 无连接传输。" * 30)
    chunks = chunk_document(md, chunk_size=200, overlap=20)
    assert len(chunks) >= 2
    assert any("第一章" in c.heading_path for c in chunks)

    dups = find_duplicate_indices(
        [
            "TCP 建立连接需要几次握手？",
            "TCP 建立连接需要几次握手?",
            "UDP 协议的首部长度是多少字节？",
        ],
        existing_stems=[],
        threshold=0.78,
    )
    assert dups == {1}

    ranked = retrieve_top_chunks(
        "UDP 首部",
        [
            {"heading_path": "第一章", "content_text": "TCP 拥塞控制与慢开始算法"},
            {"heading_path": "第二章", "content_text": "UDP 首部仅占 8 字节"},
        ],
        top_k=1,
    )
    assert ranked[0]["heading_path"] == "第二章"


async def test_reference_bank_and_batched_resume(client: AsyncClient) -> None:
    """Verify reference bank profiling, batch splitting, partial failure, and resume."""
    conv_id = (await client.post("/api/conversations", json={"title": "Part B Test"})).json()["id"]

    # Upload study material (Stage 1 chunk summary + Stage 2 module planning).
    async def _mock_planner_llm(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        if schema_model is ChunkSummaryOutput:
            return ChunkSummaryOutput(summary="TCP 握手与拥塞控制要点")
        if schema_model is ModulePlanOutput:
            return ModulePlanOutput(
                modules=[PlannedModule(title="传输层", summary="TCP 与 UDP", source_chunk_ids=[], source_doc_ids=[])]
            )
        if schema_model is ReferenceProfileOutput:
            return ReferenceProfileOutput(
                style_summary="偏重概念辨析与数字细节",
                covered_topics=["TCP 最小首部长度"],
                sample_stems=["TCP 首部最小长度为多少字节？"],
            )
        raise AssertionError(f"Unexpected schema {schema_model}")

    with patch("doc2drill.agents.planner.call_llm_structured", side_effect=_mock_planner_llm):
        up_study = await client.post(
            f"/api/conversations/{conv_id}/documents",
            files=[("files", ("net.md", b"# TCP\nTCP three-way handshake and congestion control.", "text/markdown"))],
            data={"doc_role": "study_material"},
        )
        assert up_study.status_code == 200
        if _planning_tasks:
            await asyncio.gather(*list(_planning_tasks))
        detail_study = (await client.get(f"/api/conversations/{conv_id}/detail")).json()
        assert detail_study["conversation"]["planning_status"] == "ready"
        module_id = detail_study["modules"][0]["id"]

        up_ref = await client.post(
            f"/api/conversations/{conv_id}/documents",
            files=[("files", ("past_exam.md", "1. TCP 首部最小长度为多少字节？".encode("utf-8"), "text/markdown"))],
            data={"doc_role": "reference_bank"},
        )
        assert up_ref.status_code == 200
        if _planning_tasks:
            await asyncio.gather(*list(_planning_tasks))
        detail_ref = (await client.get(f"/api/conversations/{conv_id}/detail")).json()
        assert detail_ref["reference_profile"]["style_summary"] == "偏重概念辨析与数字细节"

    # Dispatch 10 questions (splits into 2 batches since batch_size=8).
    quiz_plan = QuizDispatchPlan(
        title="网络大测",
        allocations=[
            ModuleAllocation(
                module_id=module_id,
                module_title="传输层",
                single_choice=10,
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
            reply="已规划 10 道题，分批生成中。", used_tools=True
        )

    distinct_topics = [
        "TCP 三次握手建立连接",
        "UDP 报文首部字节长度",
        "HTTP 状态码 304 含义",
        "HTTPS 混合加密机制",
        "DNS 域名解析递归查询",
        "ARP 地址解析协议作用",
        "NAT 网络地址转换原理",
        "慢开始拥塞窗口增长",
        "快重传触发条件说明",
        "QUIC 基于 UDP 的特性",
    ]
    call_counter = {"n": 0}

    async def _mock_gen(**kwargs):
        call_counter["n"] += 1
        alloc: ModuleAllocation = kwargs["allocation"]
        # Fail persistently on batch 2 (exceeds batch_max_retries=2) so partial_failed is triggered.
        if alloc.total == 2:
            raise RuntimeError("Simulated persistent failure on batch 2")
        return [
            GeneratedQuestion(
                question_type="single_choice",
                stem=f"关于{distinct_topics[(call_counter['n'] * 5 + i) % len(distinct_topics)]}，下列哪项准确？",
                options=["A. 1", "B. 2", "C. 3", "D. 4"],
                correct_answer="A",
                answer_hint="参考教材",
            )
            for i in range(alloc.total)
        ]

    with (
        patch(
            "api.chat_agent_service.call_llm_chat_with_tools",
            side_effect=_fake_chat,
        ),
        patch("api.quiz_service.generate_module_questions", side_effect=_mock_gen),
        patch("api.quiz_service.asyncio.sleep", new=AsyncMock()),
    ):
        chat_res = await client.post(
            f"/api/conversations/{conv_id}/chat",
            json={"message": "出 10 道单选题"},
        )
        assert chat_res.status_code == 200
        qs_id = chat_res.json()["quiz_set"]["id"]
        if _background_tasks:
            await asyncio.gather(*list(_background_tasks))

    mid_state = (await client.get(f"/api/quiz-sets/{qs_id}")).json()
    assert mid_state["quiz_set"]["status"] == "partial_failed"
    assert mid_state["quiz_set"]["completed_batches"] == 1
    assert mid_state["quiz_set"]["total_batches"] == 2
    assert len(mid_state["questions"]) == 8

    # Resume only runs the remaining failed batch.
    resume_topics = ["ICMP 差错报告报文类型", "BGP 边界网关协议作用"]

    async def _mock_gen_resume(**kwargs):
        alloc: ModuleAllocation = kwargs["allocation"]
        return [
            GeneratedQuestion(
                question_type="single_choice",
                stem=f"关于{resume_topics[i % len(resume_topics)]}，说法正确的是？",
                options=["A. 1", "B. 2", "C. 3", "D. 4"],
                correct_answer="B",
                answer_hint="参考教材",
            )
            for i in range(alloc.total)
        ]

    with patch("api.quiz_service.generate_module_questions", side_effect=_mock_gen_resume):
        res_resume = await client.post(f"/api/quiz-sets/{qs_id}/resume")
        assert res_resume.status_code == 200
        if _background_tasks:
            await asyncio.gather(*list(_background_tasks))

    final_state = (await client.get(f"/api/quiz-sets/{qs_id}")).json()
    assert final_state["quiz_set"]["status"] == "ready"
    assert final_state["quiz_set"]["completed_batches"] == 2
    assert len(final_state["questions"]) == 10
