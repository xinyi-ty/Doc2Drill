"""Background async orchestration for Stage 1 chunk summarization and Stage 2 module planning."""

import asyncio
from collections import defaultdict
from typing import Optional

from loguru import logger

from doc2drill.agents.planner import (
    extract_reference_profile,
    replan_modules,
    summarize_pending_chunks_for_conversation,
)
from doc2drill.database import get_connection, utc_now_iso
from doc2drill.vision import process_pending_document_images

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
