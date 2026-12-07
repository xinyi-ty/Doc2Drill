"""Tests for Batch 1 fixes: OCR budget skipping (BUG-002) and local-rule verdict locking (BUG-007)."""

from __future__ import annotations

import time
import uuid
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from src.core.config import DocumentsConfig, get_project_config
from src.core.database import get_connection, init_db, set_db_path, utc_now_iso
from src.documents.parsers import format_image_anchor
from src.documents.vision import process_pending_document_images
from src.quiz.grader import GradingOutput
from src.quiz.grading_worker import GradingWorker


def _make_png(width: int, height: int) -> bytes:
    img = Image.new("RGB", (width, height), (240, 240, 240))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_process_pending_document_images_budget_skips_without_deleting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Timed-out OCR images stay in DB as skipped and keep their anchors for on-demand vision."""
    set_db_path(tmp_path / "test_ocr_budget.db")
    await init_db()

    conv_id = str(uuid.uuid4())
    doc_id = str(uuid.uuid4())
    tiny_id = f"img_{uuid.uuid4().hex[:12]}"
    slow_id = f"img_{uuid.uuid4().hex[:12]}"
    now = utc_now_iso()

    content_text = (
        f"# 测试课件\n"
        f"{format_image_anchor(tiny_id, '第1页', '待后台OCR解析')}\n"
        f"{format_image_anchor(slow_id, '第2页', '待后台OCR解析')}\n"
    )

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "OCR Budget Test", now, now),
        )
        await conn.execute(
            """
            INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (doc_id, conv_id, "slides.pptx", "study_material", content_text, len(content_text), now),
        )
        await conn.execute(
            """
            INSERT INTO document_images (id, document_id, conversation_id, image_index, mime_type, image_bytes, context_hint, ocr_status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (tiny_id, doc_id, conv_id, 0, "image/png", _make_png(32, 32), "第1页", now),
        )
        await conn.execute(
            """
            INSERT INTO document_images (id, document_id, conversation_id, image_index, mime_type, image_bytes, context_hint, ocr_status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (slow_id, doc_id, conv_id, 1, "image/png", _make_png(200, 200), "第2页", now),
        )
        await conn.commit()

    base_cfg = get_project_config()
    custom_docs = DocumentsConfig(
        ocr_max_concurrency=2,
        ocr_per_image_timeout_sec=0.6,
        ocr_total_budget_sec=1.0,
        ocr_min_image_side_px=64,
    )
    monkeypatch.setattr(base_cfg, "documents", custom_docs)

    def _slow_ocr(_img_bytes: bytes) -> str:
        time.sleep(2.0)
        return "迟到的 OCR 文本"

    with patch("src.documents.vision.extract_text_from_image", side_effect=_slow_ocr):
        t0 = time.monotonic()
        await process_pending_document_images(conv_id)
        elapsed = time.monotonic() - t0

    assert elapsed < 2.5

    async with get_connection() as conn:
        tiny_row = await (
            await conn.execute("SELECT id FROM document_images WHERE id = ?", (tiny_id,))
        ).fetchone()
        slow_row = await (
            await conn.execute("SELECT ocr_status FROM document_images WHERE id = ?", (slow_id,))
        ).fetchone()
        doc_row = await (
            await conn.execute("SELECT content_text FROM documents WHERE id = ?", (doc_id,))
        ).fetchone()

    assert tiny_row is None
    assert slow_row is not None
    assert slow_row["ocr_status"] == "skipped"
    assert doc_row is not None
    assert f"[图片 id={slow_id}" in str(doc_row["content_text"])
    assert f"[图片 id={tiny_id}" not in str(doc_row["content_text"])


@pytest.mark.asyncio
async def test_grading_worker_locks_local_rule_verdict_for_choice_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Async explanation for locally graded objective wrong answer must not overwrite verdict/score."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    set_db_path(tmp_path / "test_worker_lock.db")
    await init_db()

    conv_id = str(uuid.uuid4())
    mod_id = str(uuid.uuid4())
    qs_id = str(uuid.uuid4())
    q_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    now = utc_now_iso()

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "Worker Lock Test", now, now),
        )
        await conn.execute(
            "INSERT INTO knowledge_modules (id, conversation_id, title, summary, source_doc_ids, sort_order, created_at) VALUES (?, ?, ?, ?, '[]', 0, ?)",
            (mod_id, conv_id, "测试模块", "摘要", now),
        )
        await conn.execute(
            "INSERT INTO quiz_sets (id, conversation_id, title, status, total_count, created_at) VALUES (?, ?, ?, 'ready', 1, ?)",
            (qs_id, conv_id, "测试题集", now),
        )
        await conn.execute(
            """
            INSERT INTO questions (id, quiz_set_id, module_id, module_title, question_type, stem, options, correct_answer, answer_hint, source_chunk_ids, sort_order)
            VALUES (?, ?, ?, '测试模块', 'single_choice', '题干', '["A. 对", "B. 错"]', '"A"', '提示', '["c1"]', 0)
            """,
            (q_id, qs_id, mod_id),
        )
        await conn.execute(
            """
            INSERT INTO question_attempts (id, question_id, quiz_set_id, user_answer, grading_status, grading_source, verdict, score, explanation, submitted_at)
            VALUES (?, ?, ?, '"B"', 'queued', 'local_rule', 'incorrect', 0, '本地规则判错', ?)
            """,
            (attempt_id, q_id, qs_id, now),
        )
        await conn.execute(
            "INSERT INTO grading_jobs (id, attempt_id, question_id, status, retry_count, created_at, updated_at) VALUES (?, ?, ?, 'queued', 0, ?, ?)",
            (job_id, attempt_id, q_id, now, now),
        )
        await conn.commit()

    fake_llm_output = GradingOutput(
        verdict="correct",
        score=100,
        explanation="Agent 3 错因解析：应选 A",
        hit_points=["要点一"],
        missed_points=["遗漏点"],
    )
    worker = GradingWorker()
    with patch("src.quiz.grading_worker.grade_attempt", AsyncMock(return_value=fake_llm_output)):
        processed = await worker._process_next_job()

    assert processed is True
    async with get_connection() as conn:
        row = await (
            await conn.execute(
                "SELECT grading_status, grading_source, verdict, score, explanation, missed_points FROM question_attempts WHERE id = ?",
                (attempt_id,),
            )
        ).fetchone()

    assert row is not None
    assert row["grading_status"] == "graded"
    assert row["grading_source"] == "local_rule"
    assert row["verdict"] == "incorrect"
    assert row["score"] == 0
    assert row["explanation"] == "Agent 3 错因解析：应选 A"
    assert "遗漏点" in str(row["missed_points"])
