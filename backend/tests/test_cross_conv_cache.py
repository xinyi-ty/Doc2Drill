"""Tests for cross-conversation content-hash artifact cache and Reviewer prefix optimization."""

from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image, ImageDraw

from api.models import ChatMessageRequest
from api.quiz_service import _build_labeled_module_text, _build_targeted_review_text
from api.routers.chat import send_chat_message
from doc2drill.agents.generator import GeneratedQuestion
from doc2drill.agents.planner import (
    ChunkSummaryOutput,
    ModulePlanOutput,
    PlannedModule,
    replan_modules,
    summarize_pending_chunks_for_conversation,
)
from doc2drill.agents.reviewer import (
    BatchReviewOutput,
    ReviewItem,
    review_batch_questions,
)
from doc2drill.database import get_connection, init_db, set_db_path, utc_now_iso
from doc2drill.llm_client import ChatAgentRunResult
from doc2drill.vision import enrich_text_with_vision_descriptions


def _make_diagram_png() -> bytes:
    img = Image.new("RGB", (200, 120), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([15, 15, 185, 105], outline=(0, 0, 0), width=3)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_cross_conversation_chunk_summary_cache_survives_delete(
    tmp_path: Path,
) -> None:
    """Verify chunk summaries are cached by content hash across conversations and survive conv deletion."""
    set_db_path(tmp_path / "cross_chunk_cache.db")
    await init_db()
    now = utc_now_iso()

    conv1, doc1, chunk1 = "conv-c1", "doc-c1", "chunk-c1"
    conv2, doc2, chunk2 = "conv-c2", "doc-c2", "chunk-c2"
    heading = "第一章 > 进程调度"
    content_1 = "时间片轮转算法按固定时间片分配 CPU 资源。\n[图片 id=img_aaaa1111 | 位置=Slide 1 | 图内OCR文字=RR Queue]"
    content_2 = "时间片轮转算法按固定时间片分配 CPU 资源。\n[图片 id=img_bbbb2222 | 位置=Slide 1 | 图内OCR文字=RR Queue]"

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'C1', ?, ?)",
            (conv1, now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'os.md', 'study_material', ?, ?, ?)",
            (doc1, conv1, content_1, len(content_1), now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, char_count, created_at) VALUES (?, ?, ?, 0, ?, ?, ?, ?)",
            (chunk1, doc1, conv1, heading, content_1, len(content_1), now),
        )
        await conn.commit()

    llm_calls = 0

    async def _fake_structured(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        nonlocal llm_calls
        llm_calls += 1
        return ChunkSummaryOutput(summary="时间片轮转调度核心原理摘要。")

    with patch("doc2drill.agents.planner.call_llm_structured", side_effect=_fake_structured):
        await summarize_pending_chunks_for_conversation(conv1)
        assert llm_calls == 1

        # Delete conversation 1 completely; global artifact_cache must survive
        async with get_connection() as conn:
            await conn.execute("DELETE FROM conversations WHERE id = ?", (conv1,))
            await conn.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'C2', ?, ?)",
                (conv2, now, now),
            )
            await conn.execute(
                "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'os_copy.md', 'study_material', ?, ?, ?)",
                (doc2, conv2, content_2, len(content_2), now),
            )
            await conn.execute(
                "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, char_count, created_at) VALUES (?, ?, ?, 0, ?, ?, ?, ?)",
                (chunk2, doc2, conv2, heading, content_2, len(content_2), now),
            )
            await conn.commit()

        await summarize_pending_chunks_for_conversation(conv2)
        assert llm_calls == 1

    async with get_connection() as conn:
        c_row = await (
            await conn.execute(
                "SELECT chunk_summary FROM document_chunks WHERE id = ?", (chunk2,)
            )
        ).fetchone()
        d_row = await (
            await conn.execute(
                "SELECT doc_summary FROM documents WHERE id = ?", (doc2,)
            )
        ).fetchone()
        assert c_row["chunk_summary"] == "时间片轮转调度核心原理摘要。"
        assert "时间片轮转调度核心原理摘要。" in d_row["doc_summary"]


@pytest.mark.asyncio
async def test_cross_conversation_vision_cache_survives_delete(
    tmp_path: Path,
) -> None:
    """Verify image vision descriptions are cached by SHA-256 across conversations even after deletion."""
    set_db_path(tmp_path / "cross_vision_cache.db")
    await init_db()
    now = utc_now_iso()
    img_bytes = _make_diagram_png()

    conv1, doc1, img1 = "conv-v1", "doc-v1", "img_first01"
    conv2, doc2, img2 = "conv-v2", "doc-v2", "img_second02"

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'V1', ?, ?)",
            (conv1, now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'a.pdf', 'study_material', 'a', 1, ?)",
            (doc1, conv1, now),
        )
        await conn.execute(
            "INSERT INTO document_images (id, document_id, conversation_id, image_index, mime_type, width, height, ocr_text, context_hint, image_bytes, created_at) VALUES (?, ?, ?, 0, 'image/png', 200, 120, 'box', 'Page 1', ?, ?)",
            (img1, doc1, conv1, img_bytes, now),
        )
        await conn.commit()

    mock_vision = AsyncMock(return_value="架构图展示了数据流经边界框的过程。")
    with patch("doc2drill.vision.call_llm_vision_text", new=mock_vision):
        res1 = await enrich_text_with_vision_descriptions(
            conv1, f"参考图：[图片 id={img1} | 位置=Page 1]"
        )
        assert "架构图展示了数据流经边界框的过程" in res1
        assert mock_vision.await_count == 1

        async with get_connection() as conn:
            await conn.execute("DELETE FROM conversations WHERE id = ?", (conv1,))
            await conn.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, 'V2', ?, ?)",
                (conv2, now, now),
            )
            await conn.execute(
                "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, 'b.pdf', 'study_material', 'b', 1, ?)",
                (doc2, conv2, now),
            )
            await conn.execute(
                "INSERT INTO document_images (id, document_id, conversation_id, image_index, mime_type, width, height, ocr_text, context_hint, image_bytes, created_at) VALUES (?, ?, ?, 0, 'image/png', 200, 120, 'box', 'Page 1', ?, ?)",
                (img2, doc2, conv2, img_bytes, now),
            )
            await conn.commit()

        res2 = await enrich_text_with_vision_descriptions(
            conv2, f"参考图：[图片 id={img2} | 位置=Page 1]"
        )
        assert "架构图展示了数据流经边界框的过程" in res2
        assert mock_vision.await_count == 1

    async with get_connection() as conn:
        row = await (
            await conn.execute(
                "SELECT vision_description FROM document_images WHERE id = ?", (img2,)
            )
        ).fetchone()
        assert row["vision_description"] == "架构图展示了数据流经边界框的过程。"


@pytest.mark.asyncio
async def test_reviewer_prefix_and_deterministic_chunk_ordering() -> None:
    """Verify Reviewer locks reference stems in system_prompt and orders cited chunks deterministically."""
    chunks = [
        {"id": "c1", "filename": "n.md", "heading_path": "第一节", "content_text": "TCP 三次握手建立连接。"},
        {"id": "c2", "filename": "n.md", "heading_path": "第二节", "content_text": "UDP 无连接不可靠传输。"},
        {"id": "c3", "filename": "n.md", "heading_path": "第三节", "content_text": "HTTP 基于 TCP 协议运行。"},
    ]
    chunks_by_id = {c["id"]: c for c in chunks}
    module_text, labeled_chunks, chunk_id_to_label = _build_labeled_module_text(chunks)

    q_reverse = GeneratedQuestion(
        question_type="short_answer",
        stem="说明 HTTP 与 TCP 三次握手建立连接的关系。",
        options=None,
        correct_answer="HTTP 基于 TCP 协议运行，需先经 TCP 三次握手建立连接。",
        answer_hint="HTTP 基于 TCP 三次握手",
        source_chunk_ids=["C3", "C1"],
    )
    targeted = _build_targeted_review_text(
        [q_reverse], labeled_chunks, chunk_id_to_label, chunks, chunks_by_id, module_text
    )
    assert targeted.index("### [C1]") < targeted.index("### [C3]")

    captured: list[tuple[str, str]] = []

    async def _fake_review(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        captured.append((system_prompt, user_prompt))
        return BatchReviewOutput(reviews=[ReviewItem(index=0, passed=True, rejection_reason="")])

    ref_stems = ["TCP 最小首部长度是多少？", "UDP 是否提供拥塞控制？"]
    with patch("doc2drill.agents.reviewer.call_llm_structured", side_effect=_fake_review):
        await review_batch_questions("模块A", targeted, [q_reverse], reference_stems=ref_stems)
        await review_batch_questions("模块B", targeted, [q_reverse], reference_stems=ref_stems)

    assert len(captured) == 2
    assert captured[0][0] == captured[1][0]
    assert "TCP 最小首部长度是多少？" in captured[0][0]
    assert "模块A" in captured[0][1]
    assert "模块B" in captured[1][1]


@pytest.mark.asyncio
async def test_module_plan_cache_hit_and_bypass(tmp_path: Path) -> None:
    """Verify module_plan cache reuses partitions across conversations unless bypassed."""
    set_db_path(tmp_path / "module_plan_cache.db")
    await init_db()
    now = utc_now_iso()

    conv1, doc1, c1_1, c1_2 = "conv-mp1", "doc-mp1", "c-mp1-1", "c-mp1-2"
    conv2, doc2, c2_1, c2_2 = "conv-mp2", "doc-mp2", "c-mp2-1", "c-mp2-2"

    async with get_connection() as conn:
        for conv_id, doc_id, c_a, c_b in (
            (conv1, doc1, c1_1, c1_2),
            (conv2, doc2, c2_1, c2_2),
        ):
            await conn.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) "
                "VALUES (?, 'T', ?, ?)",
                (conv_id, now, now),
            )
            await conn.execute(
                "INSERT INTO documents (id, conversation_id, filename, doc_role, "
                "content_text, char_count, created_at) "
                "VALUES (?, ?, 'ml.pdf', 'study_material', 'txt', 3, ?)",
                (doc_id, conv_id, now),
            )
            await conn.execute(
                "INSERT INTO document_chunks (id, document_id, conversation_id, "
                "chunk_index, heading_path, content_text, char_count, chunk_summary, "
                "created_at) VALUES (?, ?, ?, 0, '第1章', '线性回归基础', 6, '回归摘要', ?)",
                (c_a, doc_id, conv_id, now),
            )
            await conn.execute(
                "INSERT INTO document_chunks (id, document_id, conversation_id, "
                "chunk_index, heading_path, content_text, char_count, chunk_summary, "
                "created_at) VALUES (?, ?, ?, 1, '第2章', '梯度下降优化', 6, '梯度摘要', ?)",
                (c_b, doc_id, conv_id, now),
            )
        await conn.commit()

    temps: list[object] = []

    async def _fake_plan(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        temps.append(kwargs.get("temperature"))
        return ModulePlanOutput(
            modules=[
                PlannedModule(
                    title="线性回归",
                    summary="线性回归基础",
                    source_chunk_ids=["K1"],
                    source_doc_ids=[],
                ),
                PlannedModule(
                    title="梯度下降",
                    summary="梯度下降优化",
                    source_chunk_ids=["K2"],
                    source_doc_ids=[],
                ),
            ]
        )

    with patch("doc2drill.agents.planner.call_llm_structured", side_effect=_fake_plan) as m:
        mods1 = await replan_modules(conv1)
        assert m.await_count == 1
        assert temps == [0.0]
        assert [item["title"] for item in mods1] == ["线性回归", "梯度下降"]

        mods2 = await replan_modules(conv2)
        assert m.await_count == 1
        assert [item["title"] for item in mods2] == ["线性回归", "梯度下降"]
        assert mods2[0]["source_chunk_ids"] == [c2_1]
        assert mods2[1]["source_chunk_ids"] == [c2_2]

        await replan_modules(conv2, use_cache=False)
        assert m.await_count == 2


@pytest.mark.asyncio
async def test_chat_replan_modules_custom_instruction(tmp_path: Path) -> None:
    """Verify chat replan_modules adjusts existing modules without polluting cache."""
    set_db_path(tmp_path / "chat_replan_modules.db")
    await init_db()
    now = utc_now_iso()

    conv1, doc1, c1_1, c1_2 = "conv-cr1", "doc-cr1", "c-cr1-1", "c-cr1-2"
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) "
            "VALUES (?, 'T', ?, ?)",
            (conv1, now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, "
            "content_text, char_count, created_at) "
            "VALUES (?, ?, 'ml.pdf', 'study_material', 'txt', 3, ?)",
            (doc1, conv1, now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, "
            "chunk_index, heading_path, content_text, char_count, chunk_summary, "
            "created_at) VALUES (?, ?, ?, 0, '第1章', '线性回归基础', 6, '回归摘要', ?)",
            (c1_1, doc1, conv1, now),
        )
        await conn.execute(
            "INSERT INTO document_chunks (id, document_id, conversation_id, "
            "chunk_index, heading_path, content_text, char_count, chunk_summary, "
            "created_at) VALUES (?, ?, ?, 1, '第2章', '梯度下降优化', 6, '梯度摘要', ?)",
            (c1_2, doc1, conv1, now),
        )
        await conn.commit()

    async def _fake_plan(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        if "【用户调整要求】" in user_prompt:
            assert "K1" in user_prompt
            assert "把两个模块合并" in user_prompt
            return ModulePlanOutput(
                modules=[
                    PlannedModule(
                        title="回归与梯度下降",
                        summary="合并后的回归与优化模块",
                        source_chunk_ids=["K1", "K2"],
                        source_doc_ids=[],
                    )
                ]
            )
        return ModulePlanOutput(
            modules=[
                PlannedModule(
                    title="线性回归",
                    summary="线性回归基础",
                    source_chunk_ids=["K1"],
                    source_doc_ids=[],
                ),
                PlannedModule(
                    title="梯度下降",
                    summary="梯度下降优化",
                    source_chunk_ids=["K2"],
                    source_doc_ids=[],
                ),
            ]
        )

    with patch("doc2drill.agents.planner.call_llm_structured", side_effect=_fake_plan):
        await replan_modules(conv1)
        merged = await replan_modules(
            conv1, use_cache=False, custom_instruction="把两个模块合并"
        )
        assert [item["title"] for item in merged] == ["回归与梯度下降"]

        # Default module_plan cache must remain untouched by custom_instruction.
        restored = await replan_modules(conv1, use_cache=True)
        assert [item["title"] for item in restored] == ["线性回归", "梯度下降"]

    async def _fake_chat(system_prompt: str, user_prompt: str, **kwargs):
        registry = kwargs["registry"]
        tool_ctx = kwargs["tool_context"]
        _, ok = await registry.execute(
            "replan_modules",
            '{"custom_instruction": "把两个模块合并"}',
            tool_ctx,
        )
        assert ok is True
        return ChatAgentRunResult(reply="好的，正在按您的要求合并模块。", used_tools=True)

    with (
        patch(
            "api.chat_agent_service.call_llm_chat_with_tools",
            side_effect=_fake_chat,
        ),
        patch("api.chat_tools.spawn_planning", new=AsyncMock(return_value=1)) as sp,
    ):
        resp = await send_chat_message(
            conv1, ChatMessageRequest(message="把两个模块合并")
        )
        assert resp.assistant_message.content == "好的，正在按您的要求合并模块。"
        sp.assert_awaited_once_with(
            conv1,
            plan_study=True,
            plan_ref=False,
            use_module_cache=False,
            custom_instruction="把两个模块合并",
        )
