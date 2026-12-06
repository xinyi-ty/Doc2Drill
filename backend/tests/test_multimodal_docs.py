"""Tests for multi-format image extraction, local OCR, on-demand vision caching, and cascade cleanup."""

import base64
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

import docx
import pymupdf
import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches

from api.main import app
from doc2drill.agents.planner import ChatRouteDecision
from doc2drill.database import get_connection, init_db, set_db_path, utc_now_iso
from doc2drill.parsers import extract_image_ids_from_text, parse_document_with_images
from doc2drill.vision import enrich_text_with_vision_descriptions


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
    captured_structured_calls: list[dict[str, object]] = []

    async def _fake_structured(system_prompt, user_prompt, schema_model, **kwargs):
        captured_structured_calls.append({"user_prompt": user_prompt, "images": kwargs.get("images")})
        return ChatRouteDecision(intent="qa", reply="已根据图片为您解析。")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        with (
            patch("doc2drill.vision.call_llm_vision_text", new=mock_vision),
            patch("doc2drill.agents.planner.call_llm_structured", side_effect=_fake_structured),
        ):
            # 1) QA hits document image -> triggers vision once & caches it
            resp1 = await ac.post(
                f"/api/conversations/{conv_id}/chat",
                json={"message": "解释一下三次握手示意图"},
            )
            assert resp1.status_code == 200
            assert mock_vision.await_count == 1
            assert "【关联图片视觉精解】" in str(captured_structured_calls[0]["user_prompt"])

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

            uploaded = captured_structured_calls[1]["images"]
            assert isinstance(uploaded, list) and len(uploaded) == 1

            # 4) Invalid image payload returns 400/422
            bad_resp = await ac.post(
                f"/api/conversations/{conv_id}/chat",
                json={"message": "看图", "images": ["not-a-data-url"]},
            )
            assert bad_resp.status_code in (400, 422)
