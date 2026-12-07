"""Conversations and source document management endpoints."""

import asyncio
import json
import uuid
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from loguru import logger

from api.models import (
    BatchDeleteDocumentsRequest,
    ContextUsageResponse,
    ConversationDetailResponse,
    ConversationResponse,
    CreateConversationRequest,
    DocumentContentResponse,
    DocumentResponse,
    KnowledgeModuleResponse,
    MessageResponse,
    QuizSetSummaryResponse,
    ReferenceProfileResponse,
    UpdateConversationRequest,
)
from api.planning_service import spawn_planning
from doc2drill.agents.planner import get_conversation_context_usage
from doc2drill.config import get_project_config
from doc2drill.database import get_connection, utc_now_iso
from doc2drill.exceptions import Doc2DrillError, InvalidInputError, NotFoundError
from doc2drill.llm_client import get_llm_config
from doc2drill.parsers import (
    ExtractedImage,
    chunk_document,
    parse_document_with_images,
)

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


async def _load_modules_and_docs(
    conversation_id: str,
) -> tuple[
    list[DocumentResponse],
    int,
    list[KnowledgeModuleResponse],
    Optional[ReferenceProfileResponse],
]:
    async with get_connection() as conn:
        doc_cur = await conn.execute(
            """
            SELECT id, conversation_id, filename, doc_role, char_count, created_at
            FROM documents
            WHERE conversation_id = ?
            ORDER BY created_at ASC
            """,
            (conversation_id,),
        )
        doc_rows = await doc_cur.fetchall()

        mod_cur = await conn.execute(
            """
            SELECT id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at
            FROM knowledge_modules
            WHERE conversation_id = ?
            ORDER BY sort_order ASC
            """,
            (conversation_id,),
        )
        mod_rows = await mod_cur.fetchall()

        ref_cur = await conn.execute(
            "SELECT style_summary, covered_topics, updated_at FROM reference_profiles WHERE conversation_id = ?",
            (conversation_id,),
        )
        ref_row = await ref_cur.fetchone()

    docs = [DocumentResponse(**dict(r)) for r in doc_rows]
    total_chars = sum(d.char_count for d in docs)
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
        for r in mod_rows
    ]
    ref_profile = (
        ReferenceProfileResponse(
            style_summary=ref_row["style_summary"],
            covered_topics=json.loads(ref_row["covered_topics"]),
            updated_at=ref_row["updated_at"],
        )
        if ref_row
        else None
    )
    return docs, total_chars, modules, ref_profile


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
        docs, total_chars, modules, ref_profile = await _load_modules_and_docs(
            conversation_id
        )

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
                       review_rejected_count, review_discarded_count, status, error_message, created_at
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
            documents=docs,
            total_char_count=total_chars,
            modules=modules,
            reference_profile=ref_profile,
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

        docs, total_chars, modules, ref_profile = await _load_modules_and_docs(
            conversation_id
        )
        return {
            "documents": [d.model_dump() for d in docs],
            "total_char_count": total_chars,
            "modules": [m.model_dump() for m in modules],
            "reference_profile": ref_profile.model_dump() if ref_profile else None,
            "planning_status": current_planning_status,
            "planning_error": current_planning_error,
        }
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


async def _delete_documents_impl(conversation_id: str, doc_ids: list[str]) -> dict:
    """Delete one or more documents in one transaction and trigger at most one replan."""
    unique_ids = list(dict.fromkeys(doc_ids))
    if not unique_ids:
        raise InvalidInputError("请至少选择一份要删除的资料")

    await _ensure_conversation_exists(conversation_id)
    placeholders = ",".join("?" for _ in unique_ids)

    async with get_connection() as conn:
        cur = await conn.execute(
            f"SELECT id, doc_role FROM documents WHERE conversation_id = ? AND id IN ({placeholders})",
            (conversation_id, *unique_ids),
        )
        rows = await cur.fetchall()
        if not rows:
            raise NotFoundError("要删除的资料不存在")

        deleted_by_role: dict[str, int] = {}
        for row in rows:
            role = row["doc_role"]
            deleted_by_role[role] = deleted_by_role.get(role, 0) + 1

        remaining_by_role: dict[str, int] = {}
        for role, del_cnt in deleted_by_role.items():
            cnt_cur = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM documents WHERE conversation_id = ? AND doc_role = ?",
                (conversation_id, role),
            )
            cnt_row = await cnt_cur.fetchone()
            total_in_role = int(cnt_row["cnt"]) if cnt_row else 0
            remaining_by_role[role] = max(0, total_in_role - del_cnt)

        plan_study = remaining_by_role.get("study_material", 0) > 0
        plan_ref = remaining_by_role.get("reference_bank", 0) > 0
        if plan_study or plan_ref:
            await get_llm_config("agent1")

        now = utc_now_iso()
        found_ids = [row["id"] for row in rows]
        del_placeholders = ",".join("?" for _ in found_ids)
        await conn.execute(
            f"DELETE FROM documents WHERE conversation_id = ? AND id IN ({del_placeholders})",
            (conversation_id, *found_ids),
        )

        if "study_material" in deleted_by_role and remaining_by_role["study_material"] == 0:
            await conn.execute(
                "DELETE FROM knowledge_modules WHERE conversation_id = ?",
                (conversation_id,),
            )
            await conn.execute(
                "UPDATE conversations SET planning_status = 'idle', planning_error = NULL, planning_version = planning_version + 1, updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
        else:
            await conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )

        if "reference_bank" in deleted_by_role and remaining_by_role["reference_bank"] == 0:
            await conn.execute(
                "DELETE FROM reference_profiles WHERE conversation_id = ?",
                (conversation_id,),
            )

        await conn.commit()

    if plan_study or plan_ref:
        await spawn_planning(
            conversation_id,
            plan_study=plan_study,
            plan_ref=plan_ref,
        )
        next_planning_status = "planning"
    else:
        conv_after = await _ensure_conversation_exists(conversation_id)
        next_planning_status = conv_after["planning_status"]

    docs, total_chars, modules, ref_profile = await _load_modules_and_docs(
        conversation_id
    )
    return {
        "documents": [d.model_dump() for d in docs],
        "total_char_count": total_chars,
        "modules": [m.model_dump() for m in modules],
        "reference_profile": ref_profile.model_dump() if ref_profile else None,
        "planning_status": next_planning_status,
        "planning_error": None,
    }


@router.delete("/conversations/{conversation_id}/documents/{doc_id}")
async def delete_document(conversation_id: str, doc_id: str) -> dict:
    """Delete a source document and trigger Agent 1 to re-plan remaining modules."""
    try:
        return await _delete_documents_impl(conversation_id, [doc_id])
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
        return await _delete_documents_impl(conversation_id, payload.doc_ids)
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
