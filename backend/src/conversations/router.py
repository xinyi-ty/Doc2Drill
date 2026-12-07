"""Conversations and source document management endpoints."""

import asyncio
import json
import uuid
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from loguru import logger

from src.chat.schemas import ContextUsageResponse, MessageResponse
from src.conversations.schemas import (
    ConversationDetailResponse,
    ConversationResponse,
    CreateConversationRequest,
    UpdateConversationRequest,
)
from src.core.config import get_project_config
from src.core.database import get_connection, utc_now_iso
from src.core.exceptions import Doc2DrillError, InvalidInputError, NotFoundError
from src.core.llm_client import get_llm_config
from src.documents.parsers import (
    ExtractedImage,
    chunk_document,
    parse_document_with_images,
)
from src.documents.schemas import BatchDeleteDocumentsRequest, DocumentContentResponse
from src.planning.agent import get_conversation_context_usage
from src.planning.service import (
    WorkspaceSnapshot,
    delete_conversation_documents,
    load_conversation_workspace_snapshot,
    spawn_planning,
)
from src.quiz.schemas import QuizSetSummaryResponse

router = APIRouter()


async def _ensure_conversation_exists(conversation_id: str) -> dict:
    async with get_connection() as conn:
        cursor = await conn.execute(
            "SELECT id, title, planning_status, planning_error, created_at, updated_at FROM conversations WHERE id = ?",
            (conversation_id,),
        )
        row = await cursor.fetchone()
    if not row:
        raise NotFoundError("对话不存在")
    return dict(row)


def _snapshot_payload(
    snapshot: WorkspaceSnapshot,
    *,
    planning_status: Optional[str] = None,
    planning_error: Optional[str] = None,
) -> dict:
    return {
        "documents": [d.model_dump() for d in snapshot.documents],
        "total_char_count": snapshot.total_char_count,
        "modules": [m.model_dump() for m in snapshot.modules],
        "reference_profile": snapshot.reference_profile.model_dump()
        if snapshot.reference_profile
        else None,
        "planning_status": (
            planning_status if planning_status is not None else snapshot.planning_status
        ),
        "planning_error": (
            planning_error if planning_status is not None else snapshot.planning_error
        ),
    }


@router.get("/conversations", response_model=list[ConversationResponse])
async def list_conversations() -> list[ConversationResponse]:
    """List all persisted conversations ordered by most recently updated."""
    try:
        async with get_connection() as conn:
            cursor = await conn.execute(
                "SELECT id, title, planning_status, planning_error, created_at, updated_at FROM conversations ORDER BY updated_at DESC"
            )
            rows = await cursor.fetchall()
        return [ConversationResponse(**dict(r)) for r in rows]
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to list conversations: {exc}")
        raise HTTPException(status_code=500, detail="获取对话列表失败")


@router.post("/conversations", response_model=ConversationResponse)
async def create_conversation(
    payload: Optional[CreateConversationRequest] = None,
) -> ConversationResponse:
    """Create a new empty conversation workspace."""
    try:
        conv_id = str(uuid.uuid4())
        now = utc_now_iso()
        title = (
            payload.title.strip()
            if payload and payload.title and payload.title.strip()
            else "新对话"
        )
        async with get_connection() as conn:
            await conn.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (conv_id, title, now, now),
            )
            await conn.commit()
        return ConversationResponse(
            id=conv_id, title=title, created_at=now, updated_at=now
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to create conversation: {exc}")
        raise HTTPException(status_code=500, detail="创建对话失败")


@router.patch("/conversations/{conversation_id}", response_model=ConversationResponse)
async def update_conversation(
    conversation_id: str, payload: UpdateConversationRequest
) -> ConversationResponse:
    """Rename an existing conversation."""
    try:
        conv = await _ensure_conversation_exists(conversation_id)
        now = utc_now_iso()
        new_title = payload.title.strip()
        async with get_connection() as conn:
            await conn.execute(
                "UPDATE conversations SET title = ?, updated_at = ? WHERE id = ?",
                (new_title, now, conversation_id),
            )
            await conn.commit()
        return ConversationResponse(
            id=conv["id"],
            title=new_title,
            created_at=conv["created_at"],
            updated_at=now,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to update conversation: {exc}")
        raise HTTPException(status_code=500, detail="更新对话失败")


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str) -> dict[str, str]:
    """Delete a conversation and all associated documents, modules, and quizzes."""
    try:
        await _ensure_conversation_exists(conversation_id)
        async with get_connection() as conn:
            await conn.execute(
                "DELETE FROM conversations WHERE id = ?", (conversation_id,)
            )
            await conn.commit()
        return {"status": "deleted"}
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to delete conversation: {exc}")
        raise HTTPException(status_code=500, detail="删除对话失败")


@router.get(
    "/conversations/{conversation_id}/detail",
    response_model=ConversationDetailResponse,
)
async def get_conversation_detail(
    conversation_id: str,
) -> ConversationDetailResponse:
    """Return full workspace state for a conversation."""
    try:
        conv = await _ensure_conversation_exists(conversation_id)
        snapshot = await load_conversation_workspace_snapshot(conversation_id)

        async with get_connection() as conn:
            msg_cur = await conn.execute(
                """
                SELECT id, conversation_id, role, content, message_type, quiz_set_id, tool_trace, created_at
                FROM messages
                WHERE conversation_id = ?
                ORDER BY created_at ASC
                """,
                (conversation_id,),
            )
            msg_rows = await msg_cur.fetchall()

            img_cur = await conn.execute(
                """
                SELECT id, message_id
                FROM chat_images
                WHERE conversation_id = ?
                ORDER BY image_index ASC
                """,
                (conversation_id,),
            )
            images_by_msg: dict[str, list[str]] = {}
            for img_row in await img_cur.fetchall():
                images_by_msg.setdefault(str(img_row["message_id"]), []).append(
                    f"/api/chat-images/{img_row['id']}"
                )

            qs_cur = await conn.execute(
                """
                SELECT id, conversation_id, title, total_count, completed_batches, total_batches,
                       review_rejected_count, review_discarded_count, recommendation_note, status, error_message, created_at
                FROM quiz_sets WHERE conversation_id = ?
                ORDER BY created_at DESC
                """,
                (conversation_id,),
            )
            qs_rows = await qs_cur.fetchall()

        context_usage = ContextUsageResponse(
            **(await get_conversation_context_usage(conversation_id))
        )

        return ConversationDetailResponse(
            conversation=ConversationResponse(**conv),
            documents=snapshot.documents,
            total_char_count=snapshot.total_char_count,
            modules=snapshot.modules,
            reference_profile=snapshot.reference_profile,
            messages=[
                MessageResponse(
                    id=r["id"],
                    conversation_id=r["conversation_id"],
                    role=r["role"],
                    content=r["content"],
                    message_type=r["message_type"],
                    quiz_set_id=r["quiz_set_id"],
                    created_at=r["created_at"],
                    image_urls=images_by_msg.get(str(r["id"]), []),
                    tool_trace=json.loads(r["tool_trace"])
                    if r["tool_trace"]
                    else [],
                )
                for r in msg_rows
            ],
            quiz_sets=[QuizSetSummaryResponse(**dict(r)) for r in qs_rows],
            context_usage=context_usage,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to fetch conversation detail: {exc}")
        raise HTTPException(status_code=500, detail="获取对话详情失败")


@router.post("/conversations/{conversation_id}/documents")
async def upload_document(
    conversation_id: str,
    files: Optional[list[UploadFile]] = File(None),
    file: Optional[UploadFile] = File(None),
    filename: Optional[str] = Form(None),
    content: Optional[str] = Form(None),
    doc_role: str = Form("study_material"),
    skip_planning: bool = Form(False),
) -> dict:
    """Upload one or more documents (PDF/DOCX/PPTX/MD/TXT) and schedule async OCR/planning."""
    try:
        conv_row = await _ensure_conversation_exists(conversation_id)
        if doc_role not in ("study_material", "reference_bank"):
            raise InvalidInputError("doc_role 必须为 study_material 或 reference_bank")
        await get_llm_config("agent1")

        doc_cfg = get_project_config().documents
        upload_items: list[tuple[str, str, list[ExtractedImage]]] = []
        incoming_files = list(files or [])
        if file is not None:
            incoming_files.append(file)

        if incoming_files:
            for item in incoming_files:
                raw_name = item.filename or "untitled.txt"
                lower_name = raw_name.lower()
                if not any(lower_name.endswith(ext) for ext in doc_cfg.allowed_extensions):
                    allowed_str = " / ".join(doc_cfg.allowed_extensions)
                    raise InvalidInputError(f"仅支持上传 {allowed_str} 格式的资料")
                raw_bytes = await item.read()
                parsed = await asyncio.to_thread(
                    parse_document_with_images, raw_name, raw_bytes, run_ocr=False
                )
                if not parsed.text:
                    raise InvalidInputError(f"文件 {raw_name} 未提取到有效文本内容")
                upload_items.append((raw_name, parsed.text, parsed.images))
        elif content is not None and content.strip():
            upload_items.append(
                ((filename or "粘贴资料.md").strip(), content.strip(), [])
            )
        else:
            raise InvalidInputError("请提供文件或非空文本内容")

        new_chars = sum(len(t) for _, t, _ in upload_items)
        async with get_connection() as conn:
            cur = await conn.execute(
                "SELECT COALESCE(SUM(char_count), 0) AS total FROM documents WHERE conversation_id = ?",
                (conversation_id,),
            )
            row = await cur.fetchone()
            existing_total = int(row["total"]) if row else 0

        max_chars = doc_cfg.max_conversation_chars
        if existing_total + new_chars > max_chars:
            raise InvalidInputError(
                f"当前对话资料总字数将超出上限（{existing_total + new_chars} / {max_chars} 字）"
            )

        now = utc_now_iso()
        inserted_docs: list[tuple[str, str]] = []
        async with get_connection() as conn:
            for doc_name, parsed_text, parsed_images in upload_items:
                doc_id = str(uuid.uuid4())
                await conn.execute(
                    """
                    INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (doc_id, conversation_id, doc_name, doc_role, parsed_text, len(parsed_text), now),
                )
                for img in parsed_images:
                    await conn.execute(
                        """
                        INSERT INTO document_images
                        (id, document_id, conversation_id, image_index, mime_type, width, height, ocr_text, ocr_status, context_hint, image_bytes, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            img.image_id,
                            doc_id,
                            conversation_id,
                            img.image_index,
                            img.mime_type,
                            img.width,
                            img.height,
                            img.ocr_text,
                            "pending",
                            img.context_hint,
                            img.image_bytes,
                            now,
                        ),
                    )
                if doc_role == "study_material":
                    chunks = chunk_document(
                        parsed_text,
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
                inserted_docs.append((doc_id, doc_name))

            await conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            await conn.commit()

        if not skip_planning:
            await spawn_planning(
                conversation_id,
                plan_study=(doc_role == "study_material"),
                plan_ref=(doc_role == "reference_bank"),
            )
            current_planning_status = "planning"
            current_planning_error = None
        else:
            current_planning_status = str(conv_row.get("planning_status") or "idle")
            current_planning_error = conv_row.get("planning_error")

        snapshot = await load_conversation_workspace_snapshot(conversation_id)
        return _snapshot_payload(
            snapshot,
            planning_status=current_planning_status,
            planning_error=current_planning_error,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to upload document: {exc}")
        raise HTTPException(status_code=500, detail="上传资料失败")


@router.get(
    "/conversations/{conversation_id}/documents/{doc_id}/content",
    response_model=DocumentContentResponse,
)
async def get_document_content(
    conversation_id: str, doc_id: str
) -> DocumentContentResponse:
    """Return full stored text content for a source document."""
    try:
        await _ensure_conversation_exists(conversation_id)
        async with get_connection() as conn:
            cur = await conn.execute(
                """
                SELECT id, conversation_id, filename, doc_role, char_count, content_text, created_at
                FROM documents
                WHERE id = ? AND conversation_id = ?
                """,
                (doc_id, conversation_id),
            )
            row = await cur.fetchone()
        if not row:
            raise NotFoundError("资料文件不存在")
        return DocumentContentResponse(**dict(row))
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to load document content: {exc}")
        raise HTTPException(status_code=500, detail="获取资料内容失败")


@router.delete("/conversations/{conversation_id}/documents/{doc_id}")
async def delete_document(conversation_id: str, doc_id: str) -> dict:
    """Delete a source document and trigger Agent 1 to re-plan remaining modules."""
    try:
        res = await delete_conversation_documents(conversation_id, [doc_id])
        return _snapshot_payload(res.snapshot)
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to delete document: {exc}")
        raise HTTPException(status_code=500, detail="删除资料失败")


@router.post("/conversations/{conversation_id}/documents/batch-delete")
async def batch_delete_documents(
    conversation_id: str, payload: BatchDeleteDocumentsRequest
) -> dict:
    """Delete multiple source documents in one batch and trigger at most one replan."""
    try:
        res = await delete_conversation_documents(conversation_id, payload.doc_ids)
        return _snapshot_payload(res.snapshot)
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to batch delete documents: {exc}")
        raise HTTPException(status_code=500, detail="批量删除资料失败")


@router.post("/conversations/{conversation_id}/replan")
async def trigger_replan(conversation_id: str) -> dict[str, str]:
    """Manually re-trigger background two-stage module planning for a conversation."""
    try:
        await _ensure_conversation_exists(conversation_id)
        await get_llm_config("agent1")
        await spawn_planning(
            conversation_id, plan_study=True, plan_ref=False, use_module_cache=False
        )
        return {"planning_status": "planning"}
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to trigger replan: {exc}")
        raise HTTPException(status_code=500, detail="触发重新规划失败")
