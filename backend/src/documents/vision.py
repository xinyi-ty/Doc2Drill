"""On-demand multimodal image understanding and SQLite caching for quiz generation."""

import asyncio
import hashlib
import io
import os
import time
import uuid
from typing import Optional

from loguru import logger
from PIL import Image

from src.core.config import get_project_config
from src.core.database import get_connection, utc_now_iso
from src.core.llm_client import call_llm_vision_text
from src.documents.parsers import (
    chunk_document,
    extract_image_ids_from_text,
    extract_text_from_image,
    has_meaningful_ocr_text,
    update_document_image_anchors,
)

_IMAGE_LOCKS: dict[str, asyncio.Lock] = {}
_EMPTY_OCR_SENTINEL = "__EMPTY__"
_SKIPPED_OCR_SENTINEL = "__SKIPPED__"


def _is_tiny_image(image_bytes: bytes, min_side: int) -> bool:
    """Return True if either image dimension is smaller than min_side px."""
    if min_side <= 0:
        return False
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
        return w < min_side or h < min_side
    except Exception:
        return False

_VISION_SYSTEM_PROMPT = (
    "你是教学资料图像解析助手。请准确、客观地解析图片中的核心知识内容，供后续出题与质检使用。\n"
    "要求：\n"
    "1. 说明图片类型（如流程图、架构图、状态转换图、数据曲线、实验装置图、公式截图等）。\n"
    "2. 聚焦可命制考题的核心知识点：完整梳理图中的关键节点、坐标轴物理含义、流程分支条件、公式符号、箭头方向及数值对比关系。\n"
    "3. 用清晰简洁的中文分条或分段输出，控制在 350 字以内，不要编造图中不存在的信息；若仅为封面装饰、Logo 或纯排版背景，直接输出“无实质考点”。"
)


def _get_image_lock(image_id: str) -> asyncio.Lock:
    lock = _IMAGE_LOCKS.get(image_id)
    if lock is None:
        lock = asyncio.Lock()
        _IMAGE_LOCKS[image_id] = lock
    return lock


async def _describe_and_cache_image(
    row: dict[str, object],
    *,
    conversation_id: str,
    quiz_set_id: Optional[str],
) -> str:
    image_id = str(row["id"])
    cached = str(row.get("vision_description") or "").strip()
    if cached:
        return cached

    raw_bytes = row.get("image_bytes")
    if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
        return ""
    img_bytes = bytes(raw_bytes)
    img_sha256 = hashlib.sha256(img_bytes).hexdigest()

    lock = _get_image_lock(img_sha256)
    async with lock:
        async with get_connection() as conn:
            cur = await conn.execute(
                "SELECT vision_description FROM document_images WHERE id = ?",
                (image_id,),
            )
            fresh = await cur.fetchone()
            if fresh and str(fresh["vision_description"] or "").strip():
                return str(fresh["vision_description"]).strip()

            cache_cur = await conn.execute(
                """
                SELECT value_text FROM artifact_cache
                WHERE cache_type = 'vision_description' AND content_sha256 = ?
                """,
                (img_sha256,),
            )
            cached_global = await cache_cur.fetchone()
            if cached_global and str(cached_global["value_text"] or "").strip():
                reused = str(cached_global["value_text"]).strip()
                await conn.execute(
                    "UPDATE document_images SET vision_description = ? WHERE id = ?",
                    (reused, image_id),
                )
                await conn.commit()
                return reused

        hint = str(row.get("context_hint") or "").strip() or "正文"
        ocr_text = str(row.get("ocr_text") or "").strip()
        user_prompt = f"【图片所在位置】{hint}\n"
        if ocr_text:
            user_prompt += f"【本地OCR初步识别文本（仅供参考）】{ocr_text}\n"
        user_prompt += "请结合图片画面给出准确详细的知识解析："

        mime_type = str(row.get("mime_type") or "image/png")

        try:
            description = await call_llm_vision_text(
                _VISION_SYSTEM_PROMPT,
                user_prompt,
                [(mime_type, img_bytes)],
                role="agent2",
                max_tokens=900,
                usage_context={
                    "conversation_id": conversation_id,
                    "quiz_set_id": quiz_set_id,
                },
            )
        except Exception as exc:
            logger.warning(f"Vision analysis failed for image {image_id}, falling back to OCR: {exc}")
            return ""

        cleaned = description.strip()
        if cleaned:
            now = utc_now_iso()
            async with get_connection() as conn:
                await conn.execute(
                    "UPDATE document_images SET vision_description = ? WHERE id = ?",
                    (cleaned, image_id),
                )
                await conn.execute(
                    """
                    INSERT INTO artifact_cache (cache_type, content_sha256, value_text, created_at, updated_at)
                    VALUES ('vision_description', ?, ?, ?, ?)
                    ON CONFLICT(cache_type, content_sha256)
                    DO UPDATE SET value_text = excluded.value_text, updated_at = excluded.updated_at
                    """,
                    (img_sha256, cleaned, now, now),
                )
                await conn.commit()
        return cleaned


async def enrich_text_with_vision_descriptions(
    conversation_id: str,
    text: str,
    *,
    quiz_set_id: Optional[str] = None,
) -> str:
    """Resolve image anchors in text via cached or on-demand multimodal vision analysis."""
    image_ids = extract_image_ids_from_text(text)
    if not image_ids:
        return text

    placeholders = ",".join("?" for _ in image_ids)
    async with get_connection() as conn:
        cur = await conn.execute(
            f"""
            SELECT id, mime_type, ocr_text, context_hint, vision_description, image_bytes
            FROM document_images
            WHERE conversation_id = ? AND id IN ({placeholders})
            """,
            (conversation_id, *image_ids),
        )
        rows = {str(r["id"]): dict(r) for r in await cur.fetchall()}

    if not rows:
        return text

    notes: list[str] = []
    for img_id in image_ids:
        row = rows.get(img_id)
        if not row:
            continue
        desc = await _describe_and_cache_image(
            row, conversation_id=conversation_id, quiz_set_id=quiz_set_id
        )
        if desc:
            hint = str(row.get("context_hint") or "").strip() or "正文"
            notes.append(f"- 图片 {img_id}（位置：{hint}）：{desc}")

    if not notes:
        return text
    return f"{text}\n\n【关联图片视觉精解】\n" + "\n".join(notes)


async def process_pending_document_images(conversation_id: str) -> None:
    """Run background OCR with artifact_cache reuse, drop no-text images, and refresh chunks."""
    async with get_connection() as conn:
        cur = await conn.execute(
            """
            SELECT id, document_id, context_hint, image_bytes
            FROM document_images
            WHERE conversation_id = ? AND ocr_status = 'pending'
            ORDER BY document_id ASC, image_index ASC
            """,
            (conversation_id,),
        )
        pending_rows = [dict(r) for r in await cur.fetchall()]

    if not pending_rows:
        return

    sha_by_img_id: dict[str, str] = {}
    unique_bytes_by_sha: dict[str, bytes] = {}
    for row in pending_rows:
        img_id = str(row["id"])
        raw_bytes = row.get("image_bytes")
        if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
            sha_by_img_id[img_id] = ""
            continue
        b = bytes(raw_bytes)
        digest = hashlib.sha256(b).hexdigest()
        sha_by_img_id[img_id] = digest
        if digest not in unique_bytes_by_sha:
            unique_bytes_by_sha[digest] = b

    cached_ocr_by_sha: dict[str, str] = {}
    if unique_bytes_by_sha:
        keys = list(unique_bytes_by_sha.keys())
        placeholders = ",".join("?" for _ in keys)
        async with get_connection() as conn:
            c_cur = await conn.execute(
                f"""
                SELECT content_sha256, value_text
                FROM artifact_cache
                WHERE cache_type = 'image_ocr' AND content_sha256 IN ({placeholders})
                """,
                keys,
            )
            cached_ocr_by_sha = {
                str(r["content_sha256"]): str(r["value_text"])
                for r in await c_cur.fetchall()
            }

    doc_cfg = get_project_config().documents
    missing_keys = [k for k in unique_bytes_by_sha if k not in cached_ocr_by_sha]
    newly_ocr: dict[str, str] = {}
    ocr_keys: list[str] = []
    for sha_key in missing_keys:
        if _is_tiny_image(unique_bytes_by_sha[sha_key], doc_cfg.ocr_min_image_side_px):
            newly_ocr[sha_key] = _EMPTY_OCR_SENTINEL
            cached_ocr_by_sha[sha_key] = _EMPTY_OCR_SENTINEL
        else:
            ocr_keys.append(sha_key)

    if ocr_keys:
        concurrency = max(1, min(doc_cfg.ocr_max_concurrency, os.cpu_count() or 2))
        sem = asyncio.Semaphore(concurrency)
        deadline = time.monotonic() + max(1.0, doc_cfg.ocr_total_budget_sec)

        async def _ocr_one(sha_key: str) -> tuple[str, str]:
            if time.monotonic() >= deadline:
                return sha_key, _SKIPPED_OCR_SENTINEL
            async with sem:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return sha_key, _SKIPPED_OCR_SENTINEL
                timeout = min(max(0.5, doc_cfg.ocr_per_image_timeout_sec), remaining)
                try:
                    text = await asyncio.wait_for(
                        asyncio.to_thread(
                            extract_text_from_image, unique_bytes_by_sha[sha_key]
                        ),
                        timeout=timeout,
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        f"OCR timed out ({timeout:.1f}s) for image sha={sha_key[:8]}, keeping anchor for on-demand vision"
                    )
                    return sha_key, _SKIPPED_OCR_SENTINEL
                return sha_key, text if has_meaningful_ocr_text(text) else _EMPTY_OCR_SENTINEL

        pairs = await asyncio.gather(*[_ocr_one(k) for k in ocr_keys])
        for k, v in pairs:
            if v != _SKIPPED_OCR_SENTINEL:
                newly_ocr[k] = v
            cached_ocr_by_sha[k] = v

    doc_updates: dict[str, dict[str, Optional[str]]] = {}
    doc_hints: dict[str, dict[str, str]] = {}
    skipped_img_ids: list[str] = []
    for row in pending_rows:
        img_id = str(row["id"])
        doc_id = str(row["document_id"])
        digest = sha_by_img_id.get(img_id, "")
        cached_val = cached_ocr_by_sha.get(digest, _EMPTY_OCR_SENTINEL) if digest else _EMPTY_OCR_SENTINEL
        if cached_val == _SKIPPED_OCR_SENTINEL:
            skipped_img_ids.append(img_id)
            continue
        ocr_val: Optional[str] = (
            None
            if (cached_val == _EMPTY_OCR_SENTINEL or not has_meaningful_ocr_text(cached_val))
            else cached_val
        )
        doc_updates.setdefault(doc_id, {})[img_id] = ocr_val
        doc_hints.setdefault(doc_id, {})[img_id] = str(row.get("context_hint") or "")

    now = utc_now_iso()
    done_cnt = 0
    deleted_cnt = 0
    async with get_connection() as conn:
        for sha_key, val in newly_ocr.items():
            await conn.execute(
                """
                INSERT INTO artifact_cache (cache_type, content_sha256, value_text, created_at, updated_at)
                VALUES ('image_ocr', ?, ?, ?, ?)
                ON CONFLICT(cache_type, content_sha256)
                DO UPDATE SET value_text = excluded.value_text, updated_at = excluded.updated_at
                """,
                (sha_key, val, now, now),
            )

        for img_id in skipped_img_ids:
            await conn.execute(
                "UPDATE document_images SET ocr_status = 'skipped' WHERE id = ?",
                (img_id,),
            )

        for doc_id, updates_map in doc_updates.items():
            if not updates_map:
                continue
            for img_id, ocr_val in updates_map.items():
                if ocr_val is None:
                    deleted_cnt += 1
                    await conn.execute(
                        "DELETE FROM document_images WHERE id = ?", (img_id,)
                    )
                else:
                    done_cnt += 1
                    await conn.execute(
                        "UPDATE document_images SET ocr_text = ?, ocr_status = 'done' WHERE id = ?",
                        (ocr_val, img_id),
                    )

            d_cur = await conn.execute(
                "SELECT doc_role, content_text FROM documents WHERE id = ?", (doc_id,)
            )
            d_row = await d_cur.fetchone()
            if not d_row:
                continue
            updated_text = update_document_image_anchors(
                str(d_row["content_text"] or ""),
                updates_map,
                doc_hints.get(doc_id),
            )
            await conn.execute(
                "UPDATE documents SET content_text = ?, char_count = ? WHERE id = ?",
                (updated_text, len(updated_text), doc_id),
            )
            if str(d_row["doc_role"]) == "study_material":
                await conn.execute(
                    "DELETE FROM document_chunks WHERE document_id = ?", (doc_id,)
                )
                chunks = chunk_document(
                    updated_text,
                    chunk_size=doc_cfg.chunk_size_chars,
                    overlap=doc_cfg.chunk_overlap_chars,
                )
                for ch in chunks:
                    await conn.execute(
                        """
                        INSERT INTO document_chunks
                        (id, document_id, conversation_id, chunk_index, heading_path, content_text, char_count, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            doc_id,
                            conversation_id,
                            ch.chunk_index,
                            ch.heading_path,
                            ch.content_text,
                            ch.char_count,
                            now,
                        ),
                    )
        await conn.commit()
    logger.info(
        f"Background image OCR finished for {conversation_id}: done={done_cnt}, empty_deleted={deleted_cnt}, skipped={len(skipped_img_ids)}"
    )
