"""Background async orchestration for Stage 1 chunk summarization and Stage 2 module planning."""

import asyncio
import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Optional

from loguru import logger

from src.core.database import get_connection, utc_now_iso
from src.core.exceptions import InvalidInputError, NotFoundError
from src.core.llm_client import get_llm_config
from src.documents.schemas import DocumentResponse
from src.documents.vision import process_pending_document_images
from src.planning.agent import (
    extract_reference_profile,
    replan_modules,
    summarize_pending_chunks_for_conversation,
)
from src.planning.schemas import KnowledgeModuleResponse, ReferenceProfileResponse

_planning_tasks: set[asyncio.Task[None]] = set()
_conv_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


async def _is_version_current(conversation_id: str, target_version: int) -> bool:
    async with get_connection() as conn:
        row = await (
            await conn.execute(
                "SELECT planning_version FROM conversations WHERE id = ?",
                (conversation_id,),
            )
        ).fetchone()
    return row is not None and int(row["planning_version"]) == target_version


async def _run_background_planning(
    conversation_id: str,
    target_version: int,
    *,
    plan_study: bool,
    plan_ref: bool,
    use_module_cache: bool = True,
    custom_instruction: Optional[str] = None,
) -> None:
    lock = _conv_locks[conversation_id]
    async with lock:
        if not await _is_version_current(conversation_id, target_version):
            return

        try:
            await process_pending_document_images(conversation_id)
            if not await _is_version_current(conversation_id, target_version):
                return

            if plan_study:
                await summarize_pending_chunks_for_conversation(conversation_id)
                if not await _is_version_current(conversation_id, target_version):
                    return
                modules = await replan_modules(
                    conversation_id,
                    use_cache=use_module_cache,
                    custom_instruction=custom_instruction,
                )
                next_status = "ready" if modules else "idle"
            else:
                next_status = "ready"

            if plan_ref:
                if not await _is_version_current(conversation_id, target_version):
                    return
                await extract_reference_profile(conversation_id)

            if not await _is_version_current(conversation_id, target_version):
                return

            async with get_connection() as conn:
                if not plan_study:
                    cur = await conn.execute(
                        "SELECT COUNT(*) AS cnt FROM knowledge_modules WHERE conversation_id = ?",
                        (conversation_id,),
                    )
                    cnt_row = await cur.fetchone()
                    next_status = "ready" if (cnt_row and int(cnt_row["cnt"]) > 0) else "idle"
                await conn.execute(
                    """
                    UPDATE conversations
                    SET planning_status = ?, planning_error = NULL, updated_at = ?
                    WHERE id = ? AND planning_version = ?
                    """,
                    (next_status, utc_now_iso(), conversation_id, target_version),
                )
                await conn.commit()
        except Exception as exc:
            logger.exception(f"Background planning failed for {conversation_id}: {exc}")
            async with get_connection() as conn:
                await conn.execute(
                    """
                    UPDATE conversations
                    SET planning_status = 'failed', planning_error = ?, updated_at = ?
                    WHERE id = ? AND planning_version = ?
                    """,
                    (str(exc), utc_now_iso(), conversation_id, target_version),
                )
                await conn.commit()


async def spawn_planning(
    conversation_id: str,
    *,
    plan_study: bool,
    plan_ref: bool,
    use_module_cache: bool = True,
    custom_instruction: Optional[str] = None,
) -> int:
    """Increment planning_version, mark conversation as planning, and spawn background task."""
    now = utc_now_iso()
    async with get_connection() as conn:
        await conn.execute(
            """
            UPDATE conversations
            SET planning_status = 'planning',
                planning_error = NULL,
                planning_version = planning_version + 1,
                updated_at = ?
            WHERE id = ?
            """,
            (now, conversation_id),
        )
        row = await (
            await conn.execute(
                "SELECT planning_version FROM conversations WHERE id = ?",
                (conversation_id,),
            )
        ).fetchone()
        await conn.commit()

    version = int(row["planning_version"]) if row else 1
    task = asyncio.create_task(
        _run_background_planning(
            conversation_id,
            version,
            plan_study=plan_study,
            plan_ref=plan_ref,
            use_module_cache=use_module_cache,
            custom_instruction=custom_instruction,
        )
    )
    _planning_tasks.add(task)
    task.add_done_callback(_planning_tasks.discard)
    return version


@dataclass
class WorkspaceSnapshot:
    """Loaded documents, knowledge modules, reference profile, and planning status."""

    documents: list[DocumentResponse]
    total_char_count: int
    modules: list[KnowledgeModuleResponse]
    reference_profile: Optional[ReferenceProfileResponse]
    planning_status: str
    planning_error: Optional[str]


async def load_conversation_workspace_snapshot(
    conversation_id: str,
) -> WorkspaceSnapshot:
    """Load current documents, modules, reference profile, and planning state."""
    async with get_connection() as conn:
        conv_row = await (
            await conn.execute(
                "SELECT planning_status, planning_error FROM conversations WHERE id = ?",
                (conversation_id,),
            )
        ).fetchone()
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
        for ref_row in ([ref_row] if ref_row else [])
    )
    resolved_ref = next(ref_profile, None)
    return WorkspaceSnapshot(
        documents=docs,
        total_char_count=total_chars,
        modules=modules,
        reference_profile=resolved_ref,
        planning_status=str(conv_row["planning_status"] or "idle") if conv_row else "idle",
        planning_error=conv_row["planning_error"] if conv_row else None,
    )


@dataclass
class DeleteDocumentsResult:
    """Result of deleting documents and reconciling modules/reference profile."""

    deleted: list[dict[str, str]]
    planning_triggered: bool
    snapshot: WorkspaceSnapshot


async def delete_conversation_documents(
    conversation_id: str,
    doc_ids: list[str],
    *,
    check_llm_config: bool = True,
) -> DeleteDocumentsResult:
    """Delete documents in one transaction, clean up empty roles, and replan if needed."""
    unique_ids = list(dict.fromkeys(doc_ids))
    if not unique_ids:
        raise InvalidInputError("请至少选择一份要删除的资料")

    placeholders = ",".join("?" for _ in unique_ids)
    async with get_connection() as conn:
        conv_row = await (
            await conn.execute(
                "SELECT id FROM conversations WHERE id = ?", (conversation_id,)
            )
        ).fetchone()
        if not conv_row:
            raise NotFoundError("对话不存在")

        cur = await conn.execute(
            f"""
            SELECT id, filename, doc_role FROM documents
            WHERE conversation_id = ? AND id IN ({placeholders})
            """,
            (conversation_id, *unique_ids),
        )
        rows = await cur.fetchall()
        if not rows:
            raise NotFoundError("要删除的资料不存在")

        deleted_by_role: dict[str, int] = {}
        for row in rows:
            role = str(row["doc_role"])
            deleted_by_role[role] = deleted_by_role.get(role, 0) + 1

        remaining_by_role: dict[str, int] = {}
        for role, del_cnt in deleted_by_role.items():
            cnt_row = await (
                await conn.execute(
                    "SELECT COUNT(*) AS cnt FROM documents WHERE conversation_id = ? AND doc_role = ?",
                    (conversation_id, role),
                )
            ).fetchone()
            total_in_role = int(cnt_row["cnt"]) if cnt_row else 0
            remaining_by_role[role] = max(0, total_in_role - del_cnt)

        plan_study = (
            "study_material" in deleted_by_role
            and remaining_by_role.get("study_material", 0) > 0
        )
        plan_ref = (
            "reference_bank" in deleted_by_role
            and remaining_by_role.get("reference_bank", 0) > 0
        )
        if check_llm_config and (plan_study or plan_ref):
            await get_llm_config("agent1")

        now = utc_now_iso()
        found_ids = [str(row["id"]) for row in rows]
        del_placeholders = ",".join("?" for _ in found_ids)
        await conn.execute(
            f"DELETE FROM documents WHERE conversation_id = ? AND id IN ({del_placeholders})",
            (conversation_id, *found_ids),
        )

        if (
            "study_material" in deleted_by_role
            and remaining_by_role.get("study_material", 0) == 0
        ):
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

        if (
            "reference_bank" in deleted_by_role
            and remaining_by_role.get("reference_bank", 0) == 0
        ):
            await conn.execute(
                "DELETE FROM reference_profiles WHERE conversation_id = ?",
                (conversation_id,),
            )

        await conn.commit()

    planning_triggered = bool(plan_study or plan_ref)
    if planning_triggered:
        await spawn_planning(
            conversation_id,
            plan_study=plan_study,
            plan_ref=plan_ref,
        )

    snapshot = await load_conversation_workspace_snapshot(conversation_id)
    if planning_triggered:
        snapshot.planning_status = "planning"
        snapshot.planning_error = None
    deleted_items: list[dict[str, Any]] = [
        {
            "id": str(r["id"]),
            "filename": str(r["filename"]),
            "doc_role": str(r["doc_role"]),
        }
        for r in rows
    ]
    return DeleteDocumentsResult(
        deleted=deleted_items,
        planning_triggered=planning_triggered,
        snapshot=snapshot,
    )
