"""Conversations and source document management endpoints."""

import json
import uuid
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from loguru import logger

from api.models import (
    ConversationDetailResponse,
    ConversationResponse,
    CreateConversationRequest,
    DocumentResponse,
    KnowledgeModuleResponse,
    MessageResponse,
    QuizSetSummaryResponse,
    UpdateConversationRequest,
)
from doc2drill.agents.planner import replan_modules
from doc2drill.config import get_project_config
from doc2drill.database import get_connection, utc_now_iso
from doc2drill.exceptions import Doc2DrillError, InvalidInputError, NotFoundError
from doc2drill.llm_client import get_llm_config

router = APIRouter()


async def _ensure_conversation_exists(conversation_id: str) -> dict:
    async with get_connection() as conn:
        cursor = await conn.execute(
            "SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?",
            (conversation_id,),
        )
        row = await cursor.fetchone()
    if not row:
        raise NotFoundError("对话不存在")
    return dict(row)


async def _load_modules_and_docs(
    conversation_id: str,
) -> tuple[list[DocumentResponse], int, list[KnowledgeModuleResponse]]:
    async with get_connection() as conn:
        doc_cur = await conn.execute(
            """
            SELECT id, conversation_id, filename, char_count, created_at
            FROM documents
            WHERE conversation_id = ?
            ORDER BY created_at ASC
            """,
            (conversation_id,),
        )
        doc_rows = await doc_cur.fetchall()

        mod_cur = await conn.execute(
            """
            SELECT id, conversation_id, title, summary, source_doc_ids, sort_order, created_at
            FROM knowledge_modules
            WHERE conversation_id = ?
            ORDER BY sort_order ASC
            """,
            (conversation_id,),
        )
        mod_rows = await mod_cur.fetchall()

    docs = [DocumentResponse(**dict(r)) for r in doc_rows]
    total_chars = sum(d.char_count for d in docs)
    modules = [
        KnowledgeModuleResponse(
            id=r["id"],
            conversation_id=r["conversation_id"],
            title=r["title"],
            summary=r["summary"],
            source_doc_ids=json.loads(r["source_doc_ids"]),
            sort_order=r["sort_order"],
            created_at=r["created_at"],
        )
        for r in mod_rows
    ]
    return docs, total_chars, modules


@router.get("/conversations", response_model=list[ConversationResponse])
async def list_conversations() -> list[ConversationResponse]:
    """List all persisted conversations ordered by most recently updated."""
    try:
        async with get_connection() as conn:
            cursor = await conn.execute(
                "SELECT id, title, created_at, updated_at FROM conversations ORDER BY updated_at DESC"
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
        docs, total_chars, modules = await _load_modules_and_docs(conversation_id)

        async with get_connection() as conn:
            msg_cur = await conn.execute(
                """
                SELECT id, conversation_id, role, content, message_type, quiz_set_id, created_at
                FROM messages
                WHERE conversation_id = ?
                ORDER BY created_at ASC
                """,
                (conversation_id,),
            )
            msg_rows = await msg_cur.fetchall()

            qs_cur = await conn.execute(
                """
                SELECT id, conversation_id, title, total_count, status, error_message, created_at
                FROM quiz_sets
                WHERE conversation_id = ?
                ORDER BY created_at DESC
                """,
                (conversation_id,),
            )
            qs_rows = await qs_cur.fetchall()

        return ConversationDetailResponse(
            conversation=ConversationResponse(**conv),
            documents=docs,
            total_char_count=total_chars,
            modules=modules,
            messages=[MessageResponse(**dict(r)) for r in msg_rows],
            quiz_sets=[QuizSetSummaryResponse(**dict(r)) for r in qs_rows],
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
    file: Optional[UploadFile] = File(None),
    filename: Optional[str] = Form(None),
    content: Optional[str] = Form(None),
) -> dict:
    """Upload a .txt/.md file or raw text and re-plan knowledge modules."""
    try:
        await _ensure_conversation_exists(conversation_id)
        # Validate LLM config before mutating documents so modules stay consistent.
        await get_llm_config("agent1")

        doc_cfg = get_project_config().documents
        if file is not None:
            raw_name = file.filename or "untitled.txt"
            lower_name = raw_name.lower()
            if not any(lower_name.endswith(ext) for ext in doc_cfg.allowed_extensions):
                allowed_str = " / ".join(doc_cfg.allowed_extensions)
                raise InvalidInputError(f"Part A 仅支持上传 {allowed_str} 格式的文本资料")
            raw_bytes = await file.read()
            try:
                text = raw_bytes.decode("utf-8").strip()
            except UnicodeDecodeError as decode_err:
                raise InvalidInputError("文件编码需为 UTF-8") from decode_err
            doc_name = raw_name
        elif content is not None and content.strip():
            text = content.strip()
            doc_name = (filename or "粘贴资料.md").strip()
        else:
            raise InvalidInputError("请提供文件或非空文本内容")

        if not text:
            raise InvalidInputError("资料内容不能为空")

        char_count = len(text)
        async with get_connection() as conn:
            cur = await conn.execute(
                "SELECT COALESCE(SUM(char_count), 0) AS total FROM documents WHERE conversation_id = ?",
                (conversation_id,),
            )
            row = await cur.fetchone()
            existing_total = int(row["total"]) if row else 0

        max_chars = doc_cfg.max_conversation_chars
        if existing_total + char_count > max_chars:
            raise InvalidInputError(
                f"当前对话资料总字数将超出 Part A 上限（{existing_total + char_count} / {max_chars} 字）"
            )

        doc_id = str(uuid.uuid4())
        now = utc_now_iso()
        async with get_connection() as conn:
            await conn.execute(
                """
                INSERT INTO documents (id, conversation_id, filename, content_text, char_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (doc_id, conversation_id, doc_name, text, char_count, now),
            )
            await conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            await conn.commit()

        try:
            await replan_modules(conversation_id)
        except Exception:
            # Roll back document insert if Agent 1 planning fails.
            async with get_connection() as conn:
                await conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
                await conn.commit()
            raise

        docs, total_chars, modules = await _load_modules_and_docs(conversation_id)
        return {
            "documents": [d.model_dump() for d in docs],
            "total_char_count": total_chars,
            "modules": [m.model_dump() for m in modules],
        }
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to upload document: {exc}")
        raise HTTPException(status_code=500, detail="上传资料失败")


@router.delete("/conversations/{conversation_id}/documents/{doc_id}")
async def delete_document(conversation_id: str, doc_id: str) -> dict:
    """Delete a source document and trigger Agent 1 to re-plan remaining modules."""
    try:
        await _ensure_conversation_exists(conversation_id)
        async with get_connection() as conn:
            cur = await conn.execute(
                "SELECT id FROM documents WHERE id = ? AND conversation_id = ?",
                (doc_id, conversation_id),
            )
            row = await cur.fetchone()
            if not row:
                raise NotFoundError("要删除的资料不存在")

            count_cur = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM documents WHERE conversation_id = ?",
                (conversation_id,),
            )
            cnt_row = await count_cur.fetchone()
            remaining_after = (int(cnt_row["cnt"]) if cnt_row else 0) - 1
            if remaining_after > 0:
                await get_llm_config("agent1")

            now = utc_now_iso()
            await conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            await conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            await conn.commit()

        await replan_modules(conversation_id)
        docs, total_chars, modules = await _load_modules_and_docs(conversation_id)
        return {
            "documents": [d.model_dump() for d in docs],
            "total_char_count": total_chars,
            "modules": [m.model_dump() for m in modules],
        }
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to delete document: {exc}")
        raise HTTPException(status_code=500, detail="删除资料失败")
