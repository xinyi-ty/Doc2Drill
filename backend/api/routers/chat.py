"""Chat interaction router delegating intent routing to Agent 1."""

import json
import uuid

from fastapi import APIRouter, HTTPException
from loguru import logger

from api.models import (
    ChatMessageRequest,
    ChatMessageResponse,
    DocumentResponse,
    KnowledgeModuleResponse,
    MessageResponse,
    QuizSetSummaryResponse,
    ReferenceProfileResponse,
)
from api.planning_service import spawn_planning
from api.quiz_service import create_batches_for_plan, spawn_quiz_generation
from doc2drill.agents.planner import route_chat_message
from doc2drill.database import get_connection, utc_now_iso
from doc2drill.exceptions import Doc2DrillError, NotFoundError

router = APIRouter()


@router.post("/conversations/{conversation_id}/chat", response_model=ChatMessageResponse)
async def send_chat_message(
    conversation_id: str, payload: ChatMessageRequest
) -> ChatMessageResponse:
    """Process a user message via Agent 1 (Q&A, document deletion, or quiz dispatch)."""
    try:
        async with get_connection() as conn:
            conv_cur = await conn.execute(
                "SELECT id, title, planning_status FROM conversations WHERE id = ?",
                (conversation_id,),
            )
            conv_row = await conv_cur.fetchone()
            if not conv_row:
                raise NotFoundError("对话不存在")

            hist_cur = await conn.execute(
                """
                SELECT role, content FROM messages
                WHERE conversation_id = ?
                ORDER BY created_at ASC
                """,
                (conversation_id,),
            )
            recent_messages = [dict(r) for r in await hist_cur.fetchall()]

        user_text = payload.message.strip()
        decision = await route_chat_message(
            conversation_id=conversation_id,
            user_message=user_text,
            recent_messages=recent_messages,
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
        async with get_connection() as conn:
            await conn.execute(
                """
                INSERT INTO messages (id, conversation_id, role, content, message_type, quiz_set_id, created_at)
                VALUES (?, ?, 'user', ?, 'text', NULL, ?)
                """,
                (user_msg_id, conversation_id, user_text, now_user),
            )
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
                next_title = user_text[:24] + ("..." if len(user_text) > 24 else "")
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

        if quiz_set_id is not None and decision.quiz_plan is not None:
            spawn_quiz_generation(quiz_set_id, conversation_id, decision.quiz_plan)

        return ChatMessageResponse(
            user_message=MessageResponse(
                id=user_msg_id,
                conversation_id=conversation_id,
                role="user",
                content=user_text,
                message_type="text",
                quiz_set_id=None,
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
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Chat request failed: {exc}")
        raise HTTPException(status_code=500, detail="对话处理失败")
