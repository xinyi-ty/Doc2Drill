"""On-demand multimodal image understanding and SQLite caching for quiz generation."""

import asyncio
from typing import Optional

from loguru import logger

from doc2drill.database import get_connection
from doc2drill.llm_client import call_llm_vision_text
from doc2drill.parsers import extract_image_ids_from_text

_IMAGE_LOCKS: dict[str, asyncio.Lock] = {}

_VISION_SYSTEM_PROMPT = (
    "你是教学资料图像解析助手。请准确、客观地解析图片中的核心知识内容，供后续出题与质检使用。\n"
    "要求：\n"
    "1. 说明图片类型（如流程图、架构图、状态转换图、数据曲线、实验装置图、公式截图等）。\n"
    "2. 完整梳理图中的关键节点、文字标签、数值、公式、箭头方向及因果/时序/对比关系。\n"
    "3. 用清晰简洁的中文分条或分段输出，控制在 350 字以内，不要编造图中不存在的信息。"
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

    lock = _get_image_lock(image_id)
    async with lock:
        async with get_connection() as conn:
            cur = await conn.execute(
                "SELECT vision_description FROM document_images WHERE id = ?",
                (image_id,),
            )
            fresh = await cur.fetchone()
            if fresh and str(fresh["vision_description"] or "").strip():
                return str(fresh["vision_description"]).strip()

        hint = str(row.get("context_hint") or "").strip() or "正文"
        ocr_text = str(row.get("ocr_text") or "").strip()
        user_prompt = f"【图片所在位置】{hint}\n"
        if ocr_text:
            user_prompt += f"【本地OCR初步识别文本（仅供参考）】{ocr_text}\n"
        user_prompt += "请结合图片画面给出准确详细的知识解析："

        raw_bytes = row.get("image_bytes")
        if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
            return ""
        mime_type = str(row.get("mime_type") or "image/png")

        try:
            description = await call_llm_vision_text(
                _VISION_SYSTEM_PROMPT,
                user_prompt,
                [(mime_type, bytes(raw_bytes))],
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
            async with get_connection() as conn:
                await conn.execute(
                    "UPDATE document_images SET vision_description = ? WHERE id = ?",
                    (cleaned, image_id),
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
