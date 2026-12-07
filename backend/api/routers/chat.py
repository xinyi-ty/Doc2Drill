"""Chat interaction router delegating intent routing to Agent 1."""

import asyncio
import base64
import binascii
import json
import re
import uuid
from io import BytesIO
from typing import Any, AsyncIterator, Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from loguru import logger
from PIL import Image

from api.chat_agent_service import ChatTurnOutcome, run_chat_turn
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
from doc2drill.agents.planner import get_conversation_context_usage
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


async def _load_chat_turn_inputs(
    conversation_id: str, payload: ChatMessageRequest
) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[str, bytes]], str, str]:
    """Validate conversation, load message history, and decode uploaded images."""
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

    decoded_images = _decode_chat_images(payload.images)
    raw_user_text = payload.message.strip()
    user_text = raw_user_text or "请解析并解答我上传的图片内容。"
    return dict(conv_row), recent_messages, decoded_images, user_text, raw_user_text


async def _persist_chat_turn_and_build_response(
    *,
    conversation_id: str,
    conv_row: dict[str, Any],
    recent_messages: list[dict[str, Any]],
    decoded_images: list[tuple[str, bytes]],
    stored_user_text: str,
    outcome: ChatTurnOutcome,
) -> ChatMessageResponse:
    """Persist user/assistant messages, images, tool trace, and build ChatMessageResponse."""
    prev_compacted_id = str(conv_row.get("compacted_upto_msg_id") or "")
    now_user = utc_now_iso()
    user_msg_id = str(uuid.uuid4())
    assistant_msg_id = str(uuid.uuid4())
    quiz_set_summary: QuizSetSummaryResponse | None = outcome.created_quiz_set
    quiz_set_id: str | None = (
        quiz_set_summary.id if quiz_set_summary is not None else None
    )
    msg_type = "quiz_card" if quiz_set_id is not None else "text"
    tool_trace_json = (
        json.dumps([s.model_dump() for s in outcome.tool_trace], ensure_ascii=False)
        if outcome.tool_trace
        else None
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
            INSERT INTO messages (id, conversation_id, role, content, message_type, quiz_set_id, tool_trace, created_at)
            VALUES (?, ?, 'assistant', ?, ?, ?, ?, ?)
            """,
            (
                assistant_msg_id,
                conversation_id,
                outcome.reply,
                msg_type,
                quiz_set_id,
                tool_trace_json,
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
            content=outcome.reply,
            message_type=msg_type,  # type: ignore[arg-type]
            quiz_set_id=quiz_set_id,
            tool_trace=outcome.tool_trace,
            created_at=now_assistant,
        ),
        modules=modules,
        documents=docs,
        planning_status=current_planning_status,
        reference_profile=ref_profile,
        quiz_set=quiz_set_summary,
        context_usage=context_usage,
    )


@router.post("/conversations/{conversation_id}/chat", response_model=ChatMessageResponse)
async def send_chat_message(
    conversation_id: str, payload: ChatMessageRequest
) -> ChatMessageResponse:
    """Process a user message via Agent 1 (Q&A, document deletion, or quiz dispatch)."""
    try:
        (
            conv_row,
            recent_messages,
            decoded_images,
            user_text,
            stored_user_text,
        ) = await _load_chat_turn_inputs(conversation_id, payload)
        outcome = await run_chat_turn(
            conversation_id=conversation_id,
            user_message=user_text,
            recent_messages=recent_messages,
            uploaded_images=decoded_images or None,
        )
        return await _persist_chat_turn_and_build_response(
            conversation_id=conversation_id,
            conv_row=conv_row,
            recent_messages=recent_messages,
            decoded_images=decoded_images,
            stored_user_text=stored_user_text,
            outcome=outcome,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Chat request failed: {exc}")
        raise HTTPException(status_code=500, detail="对话处理失败")


@router.post("/conversations/{conversation_id}/chat/stream")
async def stream_chat_message(
    conversation_id: str, payload: ChatMessageRequest, request: Request
) -> StreamingResponse:
    """Stream tool progress, text deltas, and final ChatMessageResponse over SSE."""
    try:
        (
            conv_row,
            recent_messages,
            decoded_images,
            user_text,
            stored_user_text,
        ) = await _load_chat_turn_inputs(conversation_id, payload)
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Chat stream pre-validation failed: {exc}")
        raise HTTPException(status_code=500, detail="流式对话初始化失败")

    queue: asyncio.Queue[Optional[tuple[str, dict[str, Any]]]] = asyncio.Queue()

    async def _push_event(evt: dict[str, Any]) -> None:
        evt_type = str(evt.get("type") or "status")
        body = {k: v for k, v in evt.items() if k != "type"}
        await queue.put((evt_type, body))

    async def _worker() -> None:
        try:
            outcome = await run_chat_turn(
                conversation_id=conversation_id,
                user_message=user_text,
                recent_messages=recent_messages,
                uploaded_images=decoded_images or None,
                on_event=_push_event,
                stream_text=True,
            )
            response_model = await _persist_chat_turn_and_build_response(
                conversation_id=conversation_id,
                conv_row=conv_row,
                recent_messages=recent_messages,
                decoded_images=decoded_images,
                stored_user_text=stored_user_text,
                outcome=outcome,
            )
            await queue.put(("done", response_model.model_dump()))
        except asyncio.CancelledError:
            raise
        except Doc2DrillError as exc:
            await queue.put(
                ("error", {"code": type(exc).__name__, "message": str(exc)})
            )
        except Exception as exc:
            logger.exception(f"Chat stream failed: {exc}")
            await queue.put(
                (
                    "error",
                    {"code": "INTERNAL_ERROR", "message": "对话处理失败，请稍后重试"},
                )
            )
        finally:
            await queue.put(None)

    async def _event_generator() -> AsyncIterator[str]:
        chat_task = asyncio.create_task(_worker())
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ": ping\n\n"
                    continue
                if item is None:
                    break
                evt_name, data = item
                yield f"event: {evt_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        finally:
            if not chat_task.done():
                chat_task.cancel()
            await asyncio.gather(chat_task, return_exceptions=True)

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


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
