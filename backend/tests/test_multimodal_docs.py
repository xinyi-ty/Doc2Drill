"""Tests for multi-format image extraction, local OCR, on-demand vision caching, and cascade cleanup."""

import asyncio
import base64
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

import cv2
import docx
import numpy as np
import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from api.main import app
from api.planning_service import _planning_tasks
from doc2drill.agents.planner import (
    ChunkSummaryOutput,
    ModulePlanOutput,
    PlannedModule,
)
from doc2drill.database import get_connection, init_db, set_db_path, utc_now_iso
from doc2drill.exceptions import InvalidInputError
from doc2drill.llm_client import ChatAgentRunResult
from doc2drill.parsers import (
    _has_potential_text_strokes,
    _safe_shape_type,
    extract_image_ids_from_text,
    parse_document_with_images,
)
from doc2drill.vision import (
    enrich_text_with_vision_descriptions,
    process_pending_document_images,
)


def _make_png(width: int, height: int, *, color: tuple[int, int, int] = (255, 255, 255), stripe: bool = False) -> bytes:
    img = Image.new("RGB", (width, height), color)
    if stripe:
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 10, width - 10, height - 10], outline=(0, 0, 0), width=3)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_text_png(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=320, height=110)
    page.insert_text((20, 65), text, fontsize=22, color=(0, 0, 0))
    return page.get_pixmap(dpi=150).tobytes("png")


def test_pdf_extracts_images_filters_tiny_and_runs_ocr() -> None:
    """Verify PDF parsing extracts valid images with real RapidOCR, skips tiny icons, and deduplicates."""
    diagram_png = _make_text_png("SYN ACK")
    tiny_icon = _make_png(32, 32, color=(200, 0, 0))

    pdf = pymupdf.open()
    page = pdf.new_page(width=500, height=500)
    page.insert_text((40, 50), "TCP Handshake Intro", fontsize=14)
    page.insert_image(pymupdf.Rect(40, 80, 360, 190), stream=diagram_png)
    page.insert_image(pymupdf.Rect(40, 210, 72, 242), stream=tiny_icon)
    # Duplicate image should be skipped
    page.insert_image(pymupdf.Rect(40, 260, 360, 370), stream=diagram_png)
    pdf_bytes = pdf.tobytes()

    result = parse_document_with_images("net.pdf", pdf_bytes)
    assert len(result.images) == 1
    img = result.images[0]
    assert img.context_hint == "Page 1"
    assert "SYN" in img.ocr_text.upper()
    assert f"[图片 id={img.image_id}" in result.text
    assert extract_image_ids_from_text(result.text) == [img.image_id]


def test_docx_extracts_inline_images_with_heading_context() -> None:
    """Verify DOCX parsing extracts inline images under their current heading."""
    doc = docx.Document()
    doc.add_heading("系统架构", level=1)
    doc.add_paragraph("如下为网关流转图：")
    doc.add_picture(BytesIO(_make_png(220, 140, stripe=True)), width=docx.shared.Inches(2))

    buf = BytesIO()
    doc.save(buf)

    result = parse_document_with_images(
        "arch.docx",
        buf.getvalue(),
        ocr_fn=lambda _: "API Gateway -> Auth Service",
    )
    assert len(result.images) == 1
    img = result.images[0]
    assert img.context_hint == "系统架构"
    assert "API Gateway -> Auth Service" in result.text
    assert extract_image_ids_from_text(result.text) == [img.image_id]


def test_pptx_extracts_slide_and_grouped_images() -> None:
    """Verify PPTX parsing extracts slide pictures including images inside grouped shapes."""
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "拥塞控制"
    group = slide.shapes.add_group_shape()
    group.shapes.add_picture(
        BytesIO(_make_png(240, 150, stripe=True)),
        Inches(1),
        Inches(1.5),
        width=Inches(3),
        height=Inches(2),
    )

    buf = BytesIO()
    prs.save(buf)

    result = parse_document_with_images(
        "tcp.pptx",
        buf.getvalue(),
        ocr_fn=lambda _: "cwnd ssthresh",
    )
    assert len(result.images) == 1
    img = result.images[0]
    assert img.context_hint == "Slide 1: 拥塞控制"
    assert "cwnd ssthresh" in result.text
    assert extract_image_ids_from_text(result.text) == [img.image_id]


@pytest.mark.asyncio
async def test_on_demand_vision_enrichment_caches_and_cascades(tmp_path: Path) -> None:
    """Verify vision enrichment calls VLM once, caches result in SQLite, and cascades on doc delete."""
    set_db_path(tmp_path / "vision_test.db")
    await init_db()

    now = utc_now_iso()
    conv_id = "conv-vis-1"
    doc_id = "doc-vis-1"
    img_id = "img_test12345"
    img_bytes = _make_png(200, 120, stripe=True)

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "视觉测试", now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (doc_id, conv_id, "slides.pptx", "study_material", "text", 4, now),
        )
        await conn.execute(
            """
            INSERT INTO document_images
            (id, document_id, conversation_id, image_index, mime_type, width, height, ocr_text, context_hint, image_bytes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (img_id, doc_id, conv_id, 0, "image/png", 200, 120, "A -> B", "Slide 1: 流程", img_bytes, now),
        )
        await conn.commit()

    # Pure text without anchors should not trigger vision
    plain = await enrich_text_with_vision_descriptions(conv_id, "没有图片锚点的纯文本")
    assert plain == "没有图片锚点的纯文本"

    source_text = f"## Slide 1: 流程\n[图片 id={img_id} | 位置=Slide 1: 流程 | 图内OCR文字=A -> B]"
    mock_vision = AsyncMock(return_value="流程图显示节点 A 向节点 B 发送请求。")

    with patch("doc2drill.vision.call_llm_vision_text", new=mock_vision):
        enriched_1 = await enrich_text_with_vision_descriptions(conv_id, source_text)
        enriched_2 = await enrich_text_with_vision_descriptions(conv_id, source_text)

    assert mock_vision.await_count == 1
    assert "【关联图片视觉精解】" in enriched_1
    assert "节点 A 向节点 B 发送请求" in enriched_1
    assert enriched_1 == enriched_2

    async with get_connection() as conn:
        await conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        await conn.commit()
        cur = await conn.execute("SELECT COUNT(*) AS cnt FROM document_images WHERE document_id = ?", (doc_id,))
        row = await cur.fetchone()
        assert int(row["cnt"]) == 0


@pytest.mark.asyncio
async def test_chat_qa_shares_vision_cache_and_accepts_uploaded_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify QA enriches document images into shared cache and accepts user-uploaded chat images."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "deepseek-flash")
    set_db_path(tmp_path / "chat_vision_test.db")
    await init_db()

    now = utc_now_iso()
    conv_id = "conv-qa-vis-1"
    doc_id = "doc-qa-vis-1"
    img_id = "img_qacache1"
    img_bytes = _make_png(180, 120, stripe=True)
    chunk_text = f"## Slide 1: 握手\n三次握手示意图如下：\n[图片 id={img_id} | 位置=Slide 1: 握手 | 图内OCR文字=SYN ACK]"

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "新对话", now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (doc_id, conv_id, "net.pptx", "study_material", chunk_text, len(chunk_text), now),
        )
        await conn.execute(
            """
            INSERT INTO document_chunks
            (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("chunk-qa-1", doc_id, conv_id, 0, "Slide 1: 握手", chunk_text, "三次握手", len(chunk_text), now),
        )
        await conn.execute(
            """
            INSERT INTO document_images
            (id, document_id, conversation_id, image_index, mime_type, width, height, ocr_text, context_hint, image_bytes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (img_id, doc_id, conv_id, 0, "image/png", 180, 120, "SYN ACK", "Slide 1: 握手", img_bytes, now),
        )
        await conn.commit()

    mock_vision = AsyncMock(return_value="该图展示了客户端与服务端的三次握手序列。")
    captured_chat_calls: list[dict[str, object]] = []

    async def _fake_chat(system_prompt, user_prompt, **kwargs):
        tool_out = ""
        if not kwargs.get("images"):
            registry = kwargs["registry"]
            tool_ctx = kwargs["tool_context"]
            tool_out, ok = await registry.execute(
                "search_study_materials",
                '{"query": "三次握手"}',
                tool_ctx,
            )
            assert ok is True
        captured_chat_calls.append(
            {
                "user_prompt": user_prompt,
                "images": kwargs.get("images"),
                "tool_out": tool_out,
            }
        )
        return ChatAgentRunResult(reply="已根据图片为您解析。", used_tools=bool(tool_out))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        with (
            patch("doc2drill.vision.call_llm_vision_text", new=mock_vision),
            patch("api.chat_agent_service.call_llm_chat_with_tools", side_effect=_fake_chat),
        ):
            # 1) QA hits document image via search_study_materials -> triggers vision once & caches it
            resp1 = await ac.post(
                f"/api/conversations/{conv_id}/chat",
                json={"message": "解释一下三次握手示意图"},
            )
            assert resp1.status_code == 200
            assert mock_vision.await_count == 1
            assert "【关联图片视觉精解】" in str(captured_chat_calls[0]["tool_out"])

            # 2) Subsequent quiz enrichment reuses cached vision_description with 0 extra vision calls
            enriched_for_quiz = await enrich_text_with_vision_descriptions(conv_id, chunk_text)
            assert mock_vision.await_count == 1
            assert "三次握手序列" in enriched_for_quiz

            # 3) User uploads an image directly in chat (without text)
            b64_img = base64.b64encode(img_bytes).decode("ascii")
            resp2 = await ac.post(
                f"/api/conversations/{conv_id}/chat",
                json={"message": "", "images": [f"data:image/png;base64,{b64_img}"]},
            )
            assert resp2.status_code == 200
            user_msg_payload = resp2.json()["user_message"]
            assert len(user_msg_payload["image_urls"]) == 1
            img_url = user_msg_payload["image_urls"][0]
            assert img_url.startswith("/api/chat-images/")

            # Verify detail endpoint also returns image_urls and image endpoint serves bytes
            detail_resp = await ac.get(f"/api/conversations/{conv_id}/detail")
            assert detail_resp.status_code == 200
            msgs = detail_resp.json()["messages"]
            assert any(img_url in (m.get("image_urls") or []) for m in msgs)

            img_fetch = await ac.get(img_url)
            assert img_fetch.status_code == 200
            assert img_fetch.headers["content-type"].startswith("image/")
            assert len(img_fetch.content) > 0

            uploaded = captured_chat_calls[1]["images"]
            assert isinstance(uploaded, list) and len(uploaded) == 1

            # 4) Invalid image payload returns 400/422
            bad_resp = await ac.post(
                f"/api/conversations/{conv_id}/chat",
                json={"message": "看图", "images": ["not-a-data-url"]},
            )
            assert bad_resp.status_code in (400, 422)


def test_cv_prefilter_and_pptx_pseudo_background_filter() -> None:
    """Verify fast CV filter skips gradients/soft decor across formats and PPTX skips full-slide backgrounds."""
    grad = np.tile(np.linspace(20, 220, 400, dtype=np.uint8), (240, 1))
    grad_bgr = cv2.merge([grad, np.flipud(grad), np.full_like(grad, 180)])
    grad_bytes = cv2.imencode(".png", grad_bgr)[1].tobytes()
    assert _has_potential_text_strokes(grad_bytes) is False

    text_diagram = _make_text_png("TCP State Machine")
    assert _has_potential_text_strokes(text_diagram) is True

    # PDF with gradient decorative image should skip it without OCR
    pdf = pymupdf.open()
    page = pdf.new_page(width=500, height=500)
    page.insert_text((40, 50), "Pure Text Page", fontsize=14)
    page.insert_image(pymupdf.Rect(40, 80, 440, 320), stream=grad_bytes)
    pdf_res = parse_document_with_images("decor.pdf", pdf.tobytes(), run_ocr=False)
    assert len(pdf_res.images) == 0

    # PPTX with full-slide pseudo-background picture + >=30 chars text skips the background
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "分页机制"
    slide.shapes.add_picture(
        BytesIO(text_diagram),
        Inches(0),
        Inches(0),
        width=prs.slide_width,
        height=prs.slide_height,
    )
    tx = slide.shapes.add_textbox(Inches(1), Inches(1.5), Inches(6), Inches(2))
    tx.text_frame.text = "页表用于建立逻辑页号到物理帧号之间的地址映射关系，支持按需调页。"
    pptx_buf = BytesIO()
    prs.save(pptx_buf)
    pptx_res = parse_document_with_images("bg.pptx", pptx_buf.getvalue(), run_ocr=False)
    assert len(pptx_res.images) == 0


@pytest.mark.asyncio
async def test_deferred_background_ocr_multi_pptx_and_all_formats_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify fast 200 upload (no sync OCR), background OCR across 5 PPTX + PDF/DOCX, empty-OCR discard, and artifact_cache reuse."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "deepseek-flash")
    set_db_path(tmp_path / "deferred_ocr.db")
    await init_db()

    def _build_pptx(label: str, img_bytes: bytes) -> bytes:
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        slide.shapes.title.text = label
        slide.shapes.add_picture(BytesIO(img_bytes), Inches(1), Inches(1.5), width=Inches(3), height=Inches(2))
        buf = BytesIO()
        prs.save(buf)
        return buf.getvalue()

    def _build_docx(img_bytes: bytes) -> bytes:
        d = docx.Document()
        d.add_heading("系统结构", level=1)
        d.add_picture(BytesIO(img_bytes), width=docx.shared.Inches(2))
        buf = BytesIO()
        d.save(buf)
        return buf.getvalue()

    def _build_pdf(img_bytes: bytes) -> bytes:
        p = pymupdf.open()
        pg = p.new_page(width=500, height=500)
        pg.insert_text((30, 40), "PDF正文", fontsize=14)
        pg.insert_image(pymupdf.Rect(40, 80, 360, 200), stream=img_bytes)
        return p.tobytes()

    img_text_1 = _make_text_png("Slide Diagram 1")
    img_no_text = _make_png(220, 140, stripe=True)

    ocr_calls = 0

    def _fake_ocr(raw_b: bytes) -> str:
        nonlocal ocr_calls
        ocr_calls += 1
        if raw_b == img_text_1:
            return "Pipeline Stage A -> Stage B"
        return ""

    async def _fake_planner(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        if schema_model is ChunkSummaryOutput:
            return ChunkSummaryOutput(summary="切片摘要")
        return ModulePlanOutput(
            modules=[PlannedModule(title="全量模块", summary="汇总", source_chunk_ids=[])]
        )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        conv1 = (await ac.post("/api/conversations", json={"title": "多文件"})).json()["id"]

        with (
            patch("doc2drill.vision.extract_text_from_image", side_effect=_fake_ocr),
            patch("doc2drill.agents.planner.call_llm_structured", side_effect=_fake_planner),
        ):
            # Upload 5 PPTX sequentially with skip_planning on 0..3, plus 1 DOCX & 1 PDF
            files_seq = [
                (f"deck_{i}.pptx", _build_pptx(f"Deck {i}", img_text_1 if i % 2 == 0 else img_no_text), "true")
                for i in range(5)
            ]
            files_seq.append(("notes.docx", _build_docx(img_text_1), "true"))
            files_seq.append(("ref.pdf", _build_pdf(img_no_text), "false"))

            for fname, fbytes, skip in files_seq:
                res = await ac.post(
                    f"/api/conversations/{conv1}/documents",
                    files=[("files", (fname, fbytes, "application/octet-stream"))],
                    data={"doc_role": "study_material", "skip_planning": skip},
                )
                assert res.status_code == 200

            # Upload endpoint itself ran 0 OCR calls!
            assert ocr_calls == 0

            if _planning_tasks:
                await asyncio.gather(*list(_planning_tasks))

            # Unique image streams across all 7 files: img_text_1, img_no_text (PPTX), and PyMuPDF-reencoded img_no_text (PDF)
            assert ocr_calls == 3

            async with get_connection() as conn:
                # Empty-OCR images were dropped; remaining images are all 'done' with non-empty text
                rem_rows = await (
                    await conn.execute(
                        "SELECT ocr_status, ocr_text FROM document_images WHERE conversation_id = ?",
                        (conv1,),
                    )
                ).fetchall()
                assert len(rem_rows) == 4  # deck_0, deck_2, deck_4, notes.docx
                assert all(r["ocr_status"] == "done" and "Pipeline Stage" in r["ocr_text"] for r in rem_rows)

                # Empty-OCR image anchors were stripped from documents & chunks
                d_row = await (
                    await conn.execute(
                        "SELECT content_text FROM documents WHERE conversation_id = ? AND filename = 'deck_1.pptx'",
                        (conv1,),
                    )
                ).fetchone()
                assert "[图片 id=" not in d_row["content_text"]

                # Text-bearing image anchors were enriched with OCR text in document & chunk
                d0_row = await (
                    await conn.execute(
                        "SELECT content_text FROM documents WHERE conversation_id = ? AND filename = 'deck_0.pptx'",
                        (conv1,),
                    )
                ).fetchone()
                assert "图内OCR文字=Pipeline Stage A -> Stage B" in d0_row["content_text"]

            # Upload same PPTX into a second conversation -> artifact_cache reuses OCR with 0 new OCR calls!
            conv2 = (await ac.post("/api/conversations", json={"title": "复用"})).json()["id"]
            res2 = await ac.post(
                f"/api/conversations/{conv2}/documents",
                files=[("files", ("again.pptx", _build_pptx("Again", img_text_1), "false"))],
                data={"doc_role": "study_material"},
            )
            assert res2.status_code == 200
            if _planning_tasks:
                await asyncio.gather(*list(_planning_tasks))
            assert ocr_calls == 3
            await process_pending_document_images(conv2)
            assert ocr_calls == 3


def test_pptx_resilient_against_linked_images_not_implemented_and_ole2() -> None:
    """Verify PPTX parser skips externally linked pictures (no r:embed), handles NotImplementedError shape_type, and detects OLE2 .ppt."""
    class _WeirdShape:
        @property
        def shape_type(self):
            raise NotImplementedError("unsupported shape")

    assert _safe_shape_type(_WeirdShape()) is None

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text = "Linear Regression"
    valid_img = _make_text_png("Gradient Descent")
    slide.shapes.add_picture(BytesIO(valid_img), Inches(1), Inches(1.5), width=Inches(3), height=Inches(2))
    linked_pic = slide.shapes.add_picture(BytesIO(valid_img), Inches(4.5), Inches(1.5), width=Inches(3), height=Inches(2))
    # Simulate an externally linked image where blip_rId is None -> Picture.image raises ValueError("no embedded image")
    blip = linked_pic._pic.blipFill.blip
    for attr in list(blip.attrib.keys()):
        if attr.endswith("embed"):
            del blip.attrib[attr]

    buf = BytesIO()
    prs.save(buf)
    res = parse_document_with_images("lecture.pptx", buf.getvalue(), run_ocr=False)
    assert "Linear Regression" in res.text
    assert len(res.images) == 1

    # Legacy binary .ppt / encrypted OLE2 file disguised as .pptx returns clear InvalidInputError
    with pytest.raises(InvalidInputError) as exc_info:
        parse_document_with_images("old.pptx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    assert "加密" in str(exc_info.value) or ".ppt" in str(exc_info.value)
