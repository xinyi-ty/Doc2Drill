"""Chat interaction router delegating intent routing to Agent 1."""

import base64
import binascii
import json
import re
import uuid
from io import BytesIO

from fastapi import APIRouter, HTTPException, Response
from loguru import logger
from PIL import Image

from api.models import (
    ChatMessageRequest,
    ChatMessageResponse,
    ContextUsageResponse,
    DocumentResponse,
    KnowledgeModuleResponse,
    MessageResponse,
    QuizSetSummaryResponse,
    ReferenceProfileResponse,
)
from api.planning_service import spawn_planning
from api.quiz_service import create_batches_for_plan, spawn_quiz_generation
from doc2drill.agents.planner import (
    get_conversation_context_usage,
    route_chat_message,
)
from doc2drill.database import get_connection, utc_now_iso
from doc2drill.exceptions import Doc2DrillError, InvalidInputError, NotFoundError

router = APIRouter()

_DATA_URL_RE = re.compile(
    r"^data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\r\n]+)$"
)
_MAX_CHAT_IMAGE_BYTES = 5 * 1024 * 1024


def _decode_chat_images(image_urls: list[str]) -> list[tuple[str, bytes]]:
    """Validate and normalize base64 data URLs attached to a chat turn."""
    decoded: list[tuple[str, bytes]] = []
    for raw_url in image_urls:
        match = _DATA_URL_RE.match(raw_url.strip())
        if not match:
            raise InvalidInputError("上传的图片格式无效，请使用 PNG/JPEG/WEBP 图片")
        try:
            raw_bytes = base64.b64decode(match.group(2), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise InvalidInputError("上传的图片 Base64 数据损坏") from exc
        if len(raw_bytes) > _MAX_CHAT_IMAGE_BYTES:
            raise InvalidInputError("单张问答图片大小不能超过 5MB")
        try:
            with Image.open(BytesIO(raw_bytes)) as img:
                fmt = (img.format or "").upper()
                if fmt == "PNG" and img.mode in ("RGB", "RGBA", "L"):
                    decoded.append(("image/png", raw_bytes))
                elif fmt == "JPEG" and img.mode in ("RGB", "L"):
                    decoded.append(("image/jpeg", raw_bytes))
                else:
                    converted = img.convert("RGBA" if "A" in img.getbands() else "RGB")
                    out = BytesIO()
                    converted.save(out, format="PNG")
                    decoded.append(("image/png", out.getvalue()))
        except Exception as exc:
            raise InvalidInputError("无法解析上传的图片，请确认图片文件未损坏") from exc
    return decoded


@router.post("/conversations/{conversation_id}/chat", response_model=ChatMessageResponse)
async def send_chat_message(
    conversation_id: str, payload: ChatMessageRequest
) -> ChatMessageResponse:
    """Process a user message via Agent 1 (Q&A, document deletion, or quiz dispatch)."""
    try:
        async with get_connection() as conn:
            conv_cur = await conn.execute(
                "SELECT id, title, planning_status, compacted_upto_msg_id FROM conversations WHERE id = ?",
                (conversation_id,),
            )
            conv_row = await conv_cur.fetchone()
            if not conv_row:
                raise NotFoundError("对话不存在")

            hist_cur = await conn.execute(
                """
                SELECT id, role, content FROM messages
                WHERE conversation_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (conversation_id,),
            )
            recent_messages = [dict(r) for r in await hist_cur.fetchall()]
        prev_compacted_id = str(conv_row["compacted_upto_msg_id"] or "")

        decoded_images = _decode_chat_images(payload.images)
        raw_user_text = payload.message.strip()
        user_text = raw_user_text or "请解析并解答我上传的图片内容。"
        stored_user_text = raw_user_text
        decision = await route_chat_message(
            conversation_id=conversation_id,
            user_message=user_text,
            recent_messages=recent_messages,
            uploaded_images=decoded_images or None,
        )

        now_user = utc_now_iso()
        user_msg_id = str(uuid.uuid4())
        assistant_msg_id = str(uuid.uuid4())
        quiz_set_summary: QuizSetSummaryResponse | None = None
        msg_type = "text"
        quiz_set_id: str | None = None

        if decision.intent == "delete_document" and decision.target_doc_ids:
            async with get_connection() as conn:
                placeholders = ",".join("?" for _ in decision.target_doc_ids)
                role_cur = await conn.execute(
                    f"SELECT DISTINCT doc_role FROM documents WHERE conversation_id = ? AND id IN ({placeholders})",
                    (conversation_id, *decision.target_doc_ids),
                )
                deleted_roles = {r["doc_role"] for r in await role_cur.fetchall()}
                await conn.execute(
                    f"DELETE FROM documents WHERE conversation_id = ? AND id IN ({placeholders})",
                    (conversation_id, *decision.target_doc_ids),
                )
                await conn.commit()
            if deleted_roles:
                await spawn_planning(
                    conversation_id,
                    plan_study=("study_material" in deleted_roles),
                    plan_ref=("reference_bank" in deleted_roles),
                )

        if decision.intent == "replan_modules":
            if conv_row["planning_status"] == "planning":
                decision.intent = "qa"
                decision.reply = "当前资料的知识模块正在后台规划整理中，请等待顶部状态栏规划完成后再调整模块。"
            else:
                await spawn_planning(
                    conversation_id,
                    plan_study=True,
                    plan_ref=False,
                    use_module_cache=False,
                    custom_instruction=(
                        decision.module_adjustment_instruction or user_text
                    ).strip(),
                )

        if decision.intent == "generate_quiz" and conv_row["planning_status"] == "planning":
            decision.intent = "qa"
            decision.quiz_plan = None
            decision.reply = "当前资料的知识模块正在后台规划整理中，请等待顶部状态栏规划完成后再发起出题。"

        if decision.intent == "generate_quiz" and decision.quiz_plan is not None:
            quiz_set_id = str(uuid.uuid4())
            total_count = sum(a.total for a in decision.quiz_plan.allocations)
            msg_type = "quiz_card"
            async with get_connection() as conn:
                await conn.execute(
                    """
                    INSERT INTO quiz_sets (id, conversation_id, title, total_count, completed_batches, total_batches, status, created_at)
                    VALUES (?, ?, ?, ?, 0, 0, 'generating', ?)
                    """,
                    (
                        quiz_set_id,
                        conversation_id,
                        decision.quiz_plan.title,
                        total_count,
                        now_user,
                    ),
                )
                await conn.commit()

            total_batches = await create_batches_for_plan(
                quiz_set_id, decision.quiz_plan
            )

            quiz_set_summary = QuizSetSummaryResponse(
                id=quiz_set_id,
                conversation_id=conversation_id,
                title=decision.quiz_plan.title,
                total_count=total_count,
                completed_batches=0,
                total_batches=total_batches,
                status="generating",
                error_message=None,
                created_at=now_user,
            )

        now_assistant = utc_now_iso()
        saved_image_urls: list[str] = []
        async with get_connection() as conn:
            await conn.execute(
                """
                INSERT INTO messages (id, conversation_id, role, content, message_type, quiz_set_id, created_at)
                VALUES (?, ?, 'user', ?, 'text', NULL, ?)
                """,
                (user_msg_id, conversation_id, stored_user_text, now_user),
            )
            for idx, (mime_type, img_bytes) in enumerate(decoded_images):
                img_id = str(uuid.uuid4())
                await conn.execute(
                    """
                    INSERT INTO chat_images (id, message_id, conversation_id, image_index, mime_type, image_bytes, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (img_id, user_msg_id, conversation_id, idx, mime_type, img_bytes, now_user),
                )
                saved_image_urls.append(f"/api/chat-images/{img_id}")
            await conn.execute(
                """
                INSERT INTO messages (id, conversation_id, role, content, message_type, quiz_set_id, created_at)
                VALUES (?, ?, 'assistant', ?, ?, ?, ?)
                """,
                (
                    assistant_msg_id,
                    conversation_id,
                    decision.reply,
                    msg_type,
                    quiz_set_id,
                    now_assistant,
                ),
            )
            next_title = conv_row["title"]
            if next_title == "新对话" and not recent_messages:
                title_seed = stored_user_text or "图片提问"
                next_title = title_seed[:24] + ("..." if len(title_seed) > 24 else "")
            await conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (next_title, now_assistant, conversation_id),
            )
            await conn.commit()

            doc_cur = await conn.execute(
                "SELECT id, conversation_id, filename, doc_role, char_count, created_at FROM documents WHERE conversation_id = ? ORDER BY created_at ASC",
                (conversation_id,),
            )
            docs = [DocumentResponse(**dict(r)) for r in await doc_cur.fetchall()]

            mod_cur = await conn.execute(
                "SELECT id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at FROM knowledge_modules WHERE conversation_id = ? ORDER BY sort_order ASC",
                (conversation_id,),
            )
            modules = [
                KnowledgeModuleResponse(
                    id=r["id"],
                    conversation_id=r["conversation_id"],
                    title=r["title"],
                    summary=r["summary"],
                    source_doc_ids=json.loads(r["source_doc_ids"]),
                    source_chunk_ids=json.loads(r["source_chunk_ids"] or "[]"),
                    sort_order=r["sort_order"],
                    created_at=r["created_at"],
                )
                for r in await mod_cur.fetchall()
            ]

            ref_cur = await conn.execute(
                "SELECT style_summary, covered_topics, updated_at FROM reference_profiles WHERE conversation_id = ?",
                (conversation_id,),
            )
            ref_row = await ref_cur.fetchone()
            ref_profile = (
                ReferenceProfileResponse(
                    style_summary=ref_row["style_summary"],
                    covered_topics=json.loads(ref_row["covered_topics"]),
                    updated_at=ref_row["updated_at"],
                )
                if ref_row
                else None
            )

            conv_status_row = await (
                await conn.execute(
                    "SELECT planning_status FROM conversations WHERE id = ?",
                    (conversation_id,),
                )
            ).fetchone()
            current_planning_status = (
                conv_status_row["planning_status"] if conv_status_row else "idle"
            )

        context_usage = ContextUsageResponse(
            **(
                await get_conversation_context_usage(
                    conversation_id, prev_compacted_upto_id=prev_compacted_id
                )
            )
        )

        if quiz_set_id is not None and decision.quiz_plan is not None:
            spawn_quiz_generation(quiz_set_id, conversation_id, decision.quiz_plan)

        return ChatMessageResponse(
            user_message=MessageResponse(
                id=user_msg_id,
                conversation_id=conversation_id,
                role="user",
                content=stored_user_text,
                message_type="text",
                quiz_set_id=None,
                image_urls=saved_image_urls,
                created_at=now_user,
            ),
            assistant_message=MessageResponse(
                id=assistant_msg_id,
                conversation_id=conversation_id,
                role="assistant",
                content=decision.reply,
                message_type=msg_type,  # type: ignore[arg-type]
                quiz_set_id=quiz_set_id,
                created_at=now_assistant,
            ),
            modules=modules,
            documents=docs,
            planning_status=current_planning_status,
            reference_profile=ref_profile,
            quiz_set=quiz_set_summary,
            context_usage=context_usage,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Chat request failed: {exc}")
        raise HTTPException(status_code=500, detail="对话处理失败")


@router.get("/chat-images/{image_id}")
async def get_chat_image(image_id: str) -> Response:
    """Serve a persisted user-uploaded chat image by ID."""
    try:
        async with get_connection() as conn:
            cur = await conn.execute(
                "SELECT mime_type, image_bytes FROM chat_images WHERE id = ?",
                (image_id,),
            )
            row = await cur.fetchone()
        if not row:
            raise NotFoundError("图片不存在")
        return Response(
            content=bytes(row["image_bytes"]),
            media_type=str(row["mime_type"] or "image/png"),
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to fetch chat image {image_id}: {exc}")
        raise HTTPException(status_code=500, detail="读取图片失败")
