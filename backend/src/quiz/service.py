"""Batched concurrent quiz generation, deduplication, gap-filling, and resume."""

import asyncio
import json
import random
import uuid
from collections import defaultdict
from typing import Any, Optional

from loguru import logger

from src.core.config import get_project_config
from src.core.database import get_connection, utc_now_iso
from src.core.exceptions import (
    AuthenticationError,
    ConfigurationError,
    InvalidInputError,
)
from src.documents.parsers import extract_image_ids_from_text
from src.documents.vision import enrich_text_with_vision_descriptions
from src.planning.agent import ModuleAllocation, QuizDispatchPlan
from src.quiz.dedup import (
    compute_similarity,
    find_duplicate_indices,
    retrieve_top_chunks,
)
from src.quiz.generator import (
    GeneratedQuestion,
    generate_module_questions,
    rewrite_rejected_questions,
)
from src.quiz.reviewer import review_batch_questions
from src.review.weakness import (
    build_module_weakness_context,
    format_module_weakness_for_generator,
)

_background_tasks: set[asyncio.Task[None]] = set()


def _build_labeled_module_text(
    mod_chunks: list[dict[str, Any]],
) -> tuple[str, dict[str, dict[str, Any]], dict[str, str]]:
    """Format module chunks with deterministic [C1]..[Cn] labels for citation tracking."""
    labeled_chunks: dict[str, dict[str, Any]] = {}
    chunk_id_to_label: dict[str, str] = {}
    blocks: list[str] = []
    for idx, chunk in enumerate(mod_chunks, start=1):
        label = f"C{idx}"
        labeled_chunks[label] = chunk
        chunk_id_to_label[str(chunk["id"])] = label
        blocks.append(
            f"### [{label}] {chunk['filename']} | {chunk['heading_path'] or '正文'}\n"
            f"{chunk['content_text']}"
        )
    return "\n\n---\n\n".join(blocks), labeled_chunks, chunk_id_to_label


def _resolve_question_chunk_ids(
    raw_ids: list[str],
    labeled_chunks: dict[str, dict[str, Any]],
    chunks_by_id: dict[str, dict[str, Any]],
) -> list[str]:
    """Map model-emitted chunk labels (C1/C2) or chunk IDs through a strict whitelist."""
    resolved: list[str] = []
    seen: set[str] = set()
    for raw in raw_ids or []:
        token = str(raw).strip().strip("[]").strip()
        if not token:
            continue
        upper = token.upper()
        chunk_id: str | None = None
        if upper in labeled_chunks:
            chunk_id = str(labeled_chunks[upper]["id"])
        elif token in chunks_by_id:
            chunk_id = token
        if chunk_id and chunk_id not in seen:
            seen.add(chunk_id)
            resolved.append(chunk_id)
    return resolved


def _build_targeted_review_text(
    candidates: list[GeneratedQuestion],
    labeled_chunks: dict[str, dict[str, Any]],
    chunk_id_to_label: dict[str, str],
    mod_chunks: list[dict[str, Any]],
    chunks_by_id: dict[str, dict[str, Any]],
    fallback_module_text: str,
) -> str:
    """Build focused review source text containing only chunks cited by candidate questions."""
    selected_ids: list[str] = []
    seen: set[str] = set()
    for q in candidates:
        cited = _resolve_question_chunk_ids(
            q.source_chunk_ids, labeled_chunks, chunks_by_id
        )
        if not cited and mod_chunks:
            fallback_hits = retrieve_top_chunks(
                f"{q.stem} {q.answer_hint}", mod_chunks, top_k=2
            )
            cited = [str(c["id"]) for c in fallback_hits]
        elif cited and len(mod_chunks) > len(cited):
            cited_text = "\n".join(
                str(chunks_by_id[cid]["content_text"])
                for cid in cited
                if cid in chunks_by_id
            )
            query_text = f"{q.stem} {q.answer_hint}"
            if compute_similarity(query_text, cited_text) < 0.08:
                extra_hits = retrieve_top_chunks(query_text, mod_chunks, top_k=1)
                for c in extra_hits:
                    extra_id = str(c["id"])
                    if extra_id not in cited:
                        cited.append(extra_id)
        for cid in cited:
            if cid not in seen and cid in chunks_by_id:
                seen.add(cid)
                selected_ids.append(cid)

    if not selected_ids:
        return fallback_module_text

    chunk_order = {str(c["id"]): idx for idx, c in enumerate(mod_chunks)}
    ordered_ids = sorted(selected_ids, key=lambda cid: chunk_order.get(cid, 10**9))

    blocks: list[str] = []
    for cid in ordered_ids:
        c = chunks_by_id[cid]
        label = chunk_id_to_label.get(cid, cid[:8])
        blocks.append(
            f"### [{label}] {c['filename']} | {c['heading_path'] or '正文'}\n"
            f"{c['content_text']}"
        )
    return "\n\n---\n\n".join(blocks)


def _assign_target_chunks_for_batch(
    mod_chunks: list[dict[str, Any]],
    chunk_id_to_label: dict[str, str],
    batch_rank: int,
    total_module_batches: int,
    *,
    weak_chunk_counts: Optional[dict[str, int]] = None,
    chunk_priorities: Optional[dict[str, float]] = None,
    chunk_mastery_scores: Optional[dict[str, float]] = None,
    is_adaptive: bool = False,
) -> list[str]:
    """Assign target chunk slices to each batch, rotating priority chunks to prevent bombardment."""
    total_chunks = len(mod_chunks)
    if total_chunks == 0:
        return []

    if total_module_batches <= 1 or total_chunks == 1:
        selected = mod_chunks
    elif total_chunks >= total_module_batches:
        start = (batch_rank * total_chunks) // total_module_batches
        end = ((batch_rank + 1) * total_chunks) // total_module_batches
        selected = mod_chunks[start:end] or [mod_chunks[batch_rank % total_chunks]]
    else:
        selected = [mod_chunks[batch_rank % total_chunks]]

    if is_adaptive and (weak_chunk_counts or chunk_priorities):
        def _chunk_priority(c: dict[str, Any]) -> float:
            cid = str(c["id"])
            p = float((chunk_priorities or {}).get(cid, 0.0))
            w = float((weak_chunk_counts or {}).get(cid, 0))
            return p + 0.1 * w

        weak_ranked = sorted(
            [
                c
                for c in mod_chunks
                if (weak_chunk_counts or {}).get(str(c["id"]), 0) > 0
                or (chunk_priorities or {}).get(str(c["id"]), 0.0) > 0.35
            ],
            key=lambda c: -_chunk_priority(c),
        )
        if weak_ranked:
            offset = batch_rank % len(weak_ranked)
            rotated = weak_ranked[offset:] + weak_ranked[:offset]
            seen_ids: set[str] = set()
            merged: list[dict[str, Any]] = []
            for c in rotated + selected:
                cid = str(c["id"])
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    merged.append(c)
            selected = merged[: max(len(selected), min(3, len(merged)))]

    hints: list[str] = []
    for c in selected:
        cid = str(c["id"])
        label = chunk_id_to_label.get(cid, "")
        prefix = f"[{label}] " if label else ""
        title = c.get("heading_path") or c.get("filename") or "正文"
        summary = str(c.get("chunk_summary") or "").strip()[:80] or "见原文"
        weak_cnt = (
            (weak_chunk_counts or {}).get(cid, 0) if is_adaptive else 0
        )
        m_score = (
            (chunk_mastery_scores or {}).get(cid) if is_adaptive else None
        )
        tags: list[str] = []
        if weak_cnt > 0:
            tags.append(f"历史高频错题切片，出错 {weak_cnt} 次")
        if m_score is not None:
            tags.append(f"掌握度 {int(m_score * 100)}%")
        weak_tag = f"（{'，'.join(tags)}）" if tags else ""
        hints.append(f"{prefix}{title}（{summary}）{weak_tag}")
    return hints


def _split_allocation_into_batches(
    alloc: ModuleAllocation, batch_size: int
) -> list[dict[str, int]]:
    """Split a module's type counts into chunks of at most batch_size questions."""
    items: list[str] = (
        ["single_choice"] * alloc.single_choice
        + ["multiple_choice"] * alloc.multiple_choice
        + ["fill_blank"] * alloc.fill_blank
        + ["short_answer"] * alloc.short_answer
    )
    batches: list[dict[str, int]] = []
    for i in range(0, len(items), max(1, batch_size)):
        chunk = items[i : i + max(1, batch_size)]
        counts = {
            "single_choice": chunk.count("single_choice"),
            "multiple_choice": chunk.count("multiple_choice"),
            "fill_blank": chunk.count("fill_blank"),
            "short_answer": chunk.count("short_answer"),
        }
        batches.append(counts)
    return batches


async def create_batches_for_plan(
    quiz_set_id: str, quiz_plan: QuizDispatchPlan
) -> int:
    """Persist initial pending quiz_batches for a QuizDispatchPlan."""
    batch_size = get_project_config().quiz_generation.batch_size
    now = utc_now_iso()
    batch_rows: list[tuple[Any, ...]] = []
    batch_idx = 0

    for alloc in quiz_plan.allocations:
        for counts in _split_allocation_into_batches(alloc, batch_size):
            batch_rows.append(
                (
                    str(uuid.uuid4()),
                    quiz_set_id,
                    alloc.module_id,
                    alloc.module_title,
                    batch_idx,
                    counts["single_choice"],
                    counts["multiple_choice"],
                    counts["fill_blank"],
                    counts["short_answer"],
                    alloc.focus.strip(),
                    0,
                    "pending",
                    now,
                    now,
                )
            )
            batch_idx += 1

    async with get_connection() as conn:
        for row in batch_rows:
            await conn.execute(
                """
                INSERT INTO quiz_batches
                (id, quiz_set_id, module_id, module_title, batch_index,
                 single_choice_count, multiple_choice_count, fill_blank_count,
                 short_answer_count, focus, is_gap_fill, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )
        await conn.execute(
            "UPDATE quiz_sets SET total_batches = ? WHERE id = ?",
            (len(batch_rows), quiz_set_id),
        )
        await conn.commit()

    return len(batch_rows)


async def _load_module_context(
    conversation_id: str,
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    str,
    list[str],
    list[str],
    list[str],
]:
    """Load modules, chunks, reference profile, and existing stems."""
    async with get_connection() as conn:
        chunk_cur = await conn.execute(
            """
            SELECT c.id, c.heading_path, c.content_text, c.chunk_summary, d.filename
            FROM document_chunks c
            JOIN documents d ON d.id = c.document_id
            WHERE c.conversation_id = ? AND d.doc_role = 'study_material'
            ORDER BY d.created_at ASC, c.chunk_index ASC
            """,
            (conversation_id,),
        )
        chunks_by_id = {r["id"]: dict(r) for r in await chunk_cur.fetchall()}

        mod_cur = await conn.execute(
            "SELECT id, title, summary, source_chunk_ids FROM knowledge_modules WHERE conversation_id = ?",
            (conversation_id,),
        )
        modules_by_id = {r["id"]: dict(r) for r in await mod_cur.fetchall()}

        ref_cur = await conn.execute(
            "SELECT style_summary, covered_topics, sample_stems FROM reference_profiles WHERE conversation_id = ?",
            (conversation_id,),
        )
        ref_row = await ref_cur.fetchone()

        stem_cur = await conn.execute(
            """
            SELECT q.stem FROM questions q
            JOIN quiz_sets qs ON qs.id = q.quiz_set_id
            WHERE qs.conversation_id = ?
            """,
            (conversation_id,),
        )
        existing_stems = [r["stem"] for r in await stem_cur.fetchall()]

    ref_style = ref_row["style_summary"] if ref_row else ""
    covered_topics: list[str] = json.loads(ref_row["covered_topics"]) if ref_row else []
    sample_stems: list[str] = json.loads(ref_row["sample_stems"]) if ref_row else []
    return (
        modules_by_id,
        chunks_by_id,
        ref_style,
        covered_topics,
        sample_stems,
        existing_stems + sample_stems,
    )


async def _execute_pending_batches(
    quiz_set_id: str, conversation_id: str
) -> None:
    """Run all pending batches for a quiz set with bounded concurrency and dedup."""
    cfg = get_project_config().quiz_generation
    sem = asyncio.Semaphore(cfg.max_concurrent_batches)
    dedup_lock = asyncio.Lock()

    (
        modules_by_id,
        chunks_by_id,
        ref_style,
        covered_topics,
        ref_sample_stems,
        stem_pool,
    ) = await _load_module_context(conversation_id)

    async with get_connection() as conn:
        qs_meta_row = await (
            await conn.execute(
                "SELECT style_notes, is_adaptive FROM quiz_sets WHERE id = ?",
                (quiz_set_id,),
            )
        ).fetchone()
    effective_style_notes = (
        str(qs_meta_row["style_notes"] or "").strip() if qs_meta_row else ""
    )
    is_adaptive = bool(qs_meta_row["is_adaptive"]) if qs_meta_row else False
    weakness_ctx_by_mod = (
        await build_module_weakness_context(conversation_id) if is_adaptive else {}
    )

    for round_idx in range(cfg.max_gap_fill_rounds + 1):
        async with get_connection() as conn:
            b_cur = await conn.execute(
                """
                SELECT * FROM quiz_batches
                WHERE quiz_set_id = ? AND status = 'pending'
                ORDER BY batch_index ASC
                """,
                (quiz_set_id,),
            )
            pending_batches = [dict(r) for r in await b_cur.fetchall()]

        if not pending_batches:
            break

        gap_counts: dict[tuple[str, str], dict[str, int]] = defaultdict(
            lambda: {
                "single_choice": 0,
                "multiple_choice": 0,
                "fill_blank": 0,
                "short_answer": 0,
            }
        )

        gap_focus_by_mod: dict[tuple[str, str], str] = {
            (str(pb["module_id"]), str(pb["module_title"])): str(pb.get("focus") or "")
            for pb in pending_batches
        }

        module_batch_groups: dict[str, list[str]] = defaultdict(list)
        for pb in pending_batches:
            module_batch_groups[str(pb["module_id"])].append(str(pb["id"]))
        batch_rank_map: dict[str, tuple[int, int]] = {}
        for mod_batch_ids in module_batch_groups.values():
            total_in_mod = len(mod_batch_ids)
            for rank_idx, b_id in enumerate(mod_batch_ids):
                batch_rank_map[b_id] = (rank_idx, total_in_mod)

        async def _run_one_batch(batch: dict[str, Any]) -> None:
            now = utc_now_iso()
            async with get_connection() as conn:
                await conn.execute(
                    "UPDATE quiz_batches SET status = 'running', updated_at = ? WHERE id = ?",
                    (now, batch["id"]),
                )
                await conn.commit()

            try:
                async with sem:
                    mod_row = modules_by_id.get(batch["module_id"])
                    if mod_row:
                        chunk_ids = json.loads(mod_row.get("source_chunk_ids") or "[]")
                        mod_chunks = [
                            chunks_by_id[cid] for cid in chunk_ids if cid in chunks_by_id
                        ]
                        if not mod_chunks:
                            mod_chunks = list(chunks_by_id.values())
                        mod_title = mod_row["title"]
                        mod_summary = mod_row["summary"]
                    else:
                        mod_chunks = list(chunks_by_id.values())
                        mod_title = batch["module_title"]
                        mod_summary = ""

                    module_text, labeled_chunks, chunk_id_to_label = (
                        _build_labeled_module_text(mod_chunks)
                    )
                    if extract_image_ids_from_text(module_text):
                        module_text = await enrich_text_with_vision_descriptions(
                            conversation_id, module_text, quiz_set_id=quiz_set_id
                        )
                    batch_focus = str(batch.get("focus") or "")
                    alloc = ModuleAllocation(
                        module_id=batch["module_id"],
                        module_title=mod_title,
                        single_choice=batch["single_choice_count"],
                        multiple_choice=batch["multiple_choice_count"],
                        fill_blank=batch["fill_blank_count"],
                        short_answer=batch["short_answer_count"],
                        focus=batch_focus,
                    )
                    async with dedup_lock:
                        avoid_snapshot = list(stem_pool[-30:])

                    mod_weak_ctx = weakness_ctx_by_mod.get(str(batch["module_id"]))
                    weak_chunk_counts = (
                        mod_weak_ctx.get("weak_chunk_counts") if mod_weak_ctx else None
                    )
                    chunk_priorities = (
                        mod_weak_ctx.get("chunk_priorities") if mod_weak_ctx else None
                    )
                    chunk_mastery_scores = (
                        mod_weak_ctx.get("chunk_mastery_scores")
                        if mod_weak_ctx
                        else None
                    )
                    batch_rank, total_mod_batches = batch_rank_map.get(
                        str(batch["id"]), (0, 1)
                    )
                    target_chunk_hints = _assign_target_chunks_for_batch(
                        mod_chunks,
                        chunk_id_to_label,
                        batch_rank,
                        total_mod_batches,
                        weak_chunk_counts=weak_chunk_counts,
                        chunk_priorities=chunk_priorities,
                        chunk_mastery_scores=chunk_mastery_scores,
                        is_adaptive=is_adaptive,
                    )
                    weakness_context_text = (
                        format_module_weakness_for_generator(
                            mod_weak_ctx, chunk_id_to_label
                        )
                        if is_adaptive
                        else ""
                    )

                    generated: list[GeneratedQuestion] = []
                    for retry_idx in range(cfg.batch_max_retries + 1):
                        try:
                            generated = await generate_module_questions(
                                module_title=mod_title,
                                module_summary=mod_summary,
                                module_text=module_text,
                                allocation=alloc,
                                style_notes=effective_style_notes,
                                reference_style=ref_style,
                                covered_topics=covered_topics,
                                avoid_stems=avoid_snapshot,
                                target_chunk_hints=target_chunk_hints,
                                weakness_context=weakness_context_text,
                                usage_context={
                                    "conversation_id": conversation_id,
                                    "quiz_set_id": quiz_set_id,
                                },
                            )
                            break
                        except (
                            AuthenticationError,
                            ConfigurationError,
                            InvalidInputError,
                        ):
                            raise
                        except Exception as batch_exc:
                            if retry_idx >= cfg.batch_max_retries:
                                raise
                            delay = cfg.batch_retry_base_delay_sec * (
                                2**retry_idx
                            ) + random.uniform(0, 1)
                            logger.warning(
                                f"Batch {batch['id']} transient error (attempt {retry_idx + 1}), retrying in {delay:.1f}s: {batch_exc}"
                            )
                            await asyncio.sleep(delay)

                review_logs: list[tuple[Any, ...]] = []
                rejected_delta = 0
                discarded_delta = 0

                if cfg.enable_reviewer and generated:
                    candidates = list(generated)
                    reviewed_passed: list[GeneratedQuestion] = []
                    for rev_round in range(cfg.max_review_revisions + 1):
                        review_source_text = _build_targeted_review_text(
                            candidates,
                            labeled_chunks,
                            chunk_id_to_label,
                            mod_chunks,
                            chunks_by_id,
                            module_text,
                        )
                        if extract_image_ids_from_text(review_source_text):
                            review_source_text = (
                                await enrich_text_with_vision_descriptions(
                                    conversation_id,
                                    review_source_text,
                                    quiz_set_id=quiz_set_id,
                                )
                            )
                        verdicts = await review_batch_questions(
                            module_title=mod_title,
                            module_text=review_source_text,
                            questions=candidates,
                            reference_stems=ref_sample_stems,
                            usage_context={
                                "conversation_id": conversation_id,
                                "quiz_set_id": quiz_set_id,
                            },
                        )
                        to_rewrite: list[tuple[GeneratedQuestion, str]] = []
                        rev_now = utc_now_iso()
                        for q_item, verdict in zip(candidates, verdicts):
                            if verdict.passed:
                                reviewed_passed.append(q_item)
                                review_logs.append(
                                    (
                                        str(uuid.uuid4()),
                                        quiz_set_id,
                                        batch["id"],
                                        mod_title,
                                        rev_round,
                                        q_item.stem,
                                        1,
                                        None,
                                        "accepted",
                                        rev_now,
                                    )
                                )
                            else:
                                rejected_delta += 1
                                if rev_round < cfg.max_review_revisions:
                                    to_rewrite.append((q_item, verdict.rejection_reason))
                                    review_logs.append(
                                        (
                                            str(uuid.uuid4()),
                                            quiz_set_id,
                                            batch["id"],
                                            mod_title,
                                            rev_round,
                                            q_item.stem,
                                            0,
                                            verdict.rejection_reason,
                                            "rewritten",
                                            rev_now,
                                        )
                                    )
                                else:
                                    discarded_delta += 1
                                    gap_counts[(batch["module_id"], mod_title)][
                                        q_item.question_type
                                    ] += 1
                                    review_logs.append(
                                        (
                                            str(uuid.uuid4()),
                                            quiz_set_id,
                                            batch["id"],
                                            mod_title,
                                            rev_round,
                                            q_item.stem,
                                            0,
                                            verdict.rejection_reason,
                                            "discarded",
                                            rev_now,
                                        )
                                    )
                        if not to_rewrite:
                            break
                        candidates = await rewrite_rejected_questions(
                            module_title=mod_title,
                            module_summary=mod_summary,
                            module_text=module_text,
                            rejected_items=to_rewrite,
                            reference_style=ref_style,
                            usage_context={
                                "conversation_id": conversation_id,
                                "quiz_set_id": quiz_set_id,
                            },
                        )
                    generated = reviewed_passed

                async with dedup_lock:
                    dup_indices = find_duplicate_indices(
                        [q.stem for q in generated],
                        stem_pool,
                        threshold=cfg.dedup_similarity_threshold,
                    )
                    accepted: list[GeneratedQuestion] = []
                    for i, q in enumerate(generated):
                        if i in dup_indices:
                            gap_counts[(batch["module_id"], mod_title)][
                                q.question_type
                            ] += 1
                        else:
                            accepted.append(q)
                            stem_pool.append(q.stem)

                done_now = utc_now_iso()
                async with get_connection() as conn:
                    cnt_cur = await conn.execute(
                        "SELECT COALESCE(MAX(sort_order), -1) AS max_ord FROM questions WHERE quiz_set_id = ?",
                        (quiz_set_id,),
                    )
                    cnt_row = await cnt_cur.fetchone()
                    next_order = (int(cnt_row["max_ord"]) if cnt_row else -1) + 1

                    for q in accepted:
                        q_id = str(uuid.uuid4())
                        attempt_id = str(uuid.uuid4())
                        rubric_json = (
                            json.dumps(
                                [rp.model_dump() for rp in q.rubric_points],
                                ensure_ascii=False,
                            )
                            if q.rubric_points
                            else None
                        )
                        resolved_chunk_ids = _resolve_question_chunk_ids(
                            q.source_chunk_ids, labeled_chunks, chunks_by_id
                        )
                        await conn.execute(
                            """
                            INSERT INTO questions
                            (id, quiz_set_id, batch_id, module_id, module_title, question_type,
                             stem, options, correct_answer, answer_hint, rubric_points, source_chunk_ids, sort_order)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                q_id,
                                quiz_set_id,
                                batch["id"],
                                batch["module_id"],
                                mod_title,
                                q.question_type,
                                q.stem,
                                json.dumps(q.options, ensure_ascii=False)
                                if q.options is not None
                                else None,
                                json.dumps(q.correct_answer, ensure_ascii=False),
                                q.answer_hint,
                                rubric_json,
                                json.dumps(resolved_chunk_ids, ensure_ascii=False),
                                next_order,
                            ),
                        )
                        await conn.execute(
                            """
                            INSERT INTO question_attempts
                            (id, question_id, quiz_set_id, grading_status)
                            VALUES (?, ?, ?, 'unanswered')
                            """,
                            (attempt_id, q_id, quiz_set_id),
                        )
                        next_order += 1

                    for log_row in review_logs:
                        await conn.execute(
                            """
                            INSERT INTO quiz_review_logs
                            (id, quiz_set_id, batch_id, module_title, revision_round,
                             question_stem, passed, rejection_reason, action_taken, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            log_row,
                        )

                    await conn.execute(
                        """
                        UPDATE quiz_batches
                        SET status = 'completed', error_message = NULL, updated_at = ?
                        WHERE id = ?
                        """,
                        (done_now, batch["id"]),
                    )
                    await conn.execute(
                        """
                        UPDATE quiz_sets
                        SET completed_batches = (
                            SELECT COUNT(*) FROM quiz_batches WHERE quiz_set_id = ? AND status = 'completed'
                        ),
                        total_count = (
                            SELECT COUNT(*) FROM questions WHERE quiz_set_id = ?
                        ),
                        review_rejected_count = review_rejected_count + ?,
                        review_discarded_count = review_discarded_count + ?
                        WHERE id = ?
                        """,
                        (quiz_set_id, quiz_set_id, rejected_delta, discarded_delta, quiz_set_id),
                    )
                    await conn.commit()
            except Exception as exc:
                logger.error(f"Batch {batch['id']} failed: {exc}")
                fail_now = utc_now_iso()
                async with get_connection() as conn:
                    await conn.execute(
                        """
                        UPDATE quiz_batches
                        SET status = 'failed', error_message = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (str(exc), fail_now, batch["id"]),
                    )
                    await conn.commit()

        await asyncio.gather(*[_run_one_batch(b) for b in pending_batches])

        # Spawn gap-fill batches if duplicates were dropped and rounds remain.
        total_gaps = sum(sum(c.values()) for c in gap_counts.values())
        if total_gaps == 0 or round_idx >= cfg.max_gap_fill_rounds:
            break

        now_gap = utc_now_iso()
        async with get_connection() as conn:
            max_idx_row = await (
                await conn.execute(
                    "SELECT COALESCE(MAX(batch_index), -1) AS m FROM quiz_batches WHERE quiz_set_id = ?",
                    (quiz_set_id,),
                )
            ).fetchone()
            next_b_idx = (int(max_idx_row["m"]) if max_idx_row else -1) + 1
            added_gap_batches = 0
            for (mod_id, mod_title), counts in gap_counts.items():
                if sum(counts.values()) <= 0:
                    continue
                await conn.execute(
                    """
                    INSERT INTO quiz_batches
                    (id, quiz_set_id, module_id, module_title, batch_index,
                     single_choice_count, multiple_choice_count, fill_blank_count,
                     short_answer_count, focus, is_gap_fill, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'pending', ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        quiz_set_id,
                        mod_id,
                        mod_title,
                        next_b_idx,
                        counts["single_choice"],
                        counts["multiple_choice"],
                        counts["fill_blank"],
                        counts["short_answer"],
                        gap_focus_by_mod.get((str(mod_id), str(mod_title)), ""),
                        now_gap,
                        now_gap,
                    ),
                )
                next_b_idx += 1
                added_gap_batches += 1
            if added_gap_batches > 0:
                await conn.execute(
                    """
                    UPDATE quiz_sets
                    SET total_batches = (SELECT COUNT(*) FROM quiz_batches WHERE quiz_set_id = ?)
                    WHERE id = ?
                    """,
                    (quiz_set_id, quiz_set_id),
                )
            await conn.commit()

    # Finalize quiz_sets status based on batch outcomes.
    now_end = utc_now_iso()
    async with get_connection() as conn:
        stats_row = await (
            await conn.execute(
                """
                SELECT
                    COUNT(*) AS total_b,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS done_b,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS fail_b
                FROM quiz_batches
                WHERE quiz_set_id = ?
                """,
                (quiz_set_id,),
            )
        ).fetchone()
        q_cnt_row = await (
            await conn.execute(
                "SELECT COUNT(*) AS cnt FROM questions WHERE quiz_set_id = ?",
                (quiz_set_id,),
            )
        ).fetchone()

        total_b = int(stats_row["total_b"]) if stats_row else 0
        done_b = int(stats_row["done_b"] or 0) if stats_row else 0
        fail_b = int(stats_row["fail_b"] or 0) if stats_row else 0
        q_cnt = int(q_cnt_row["cnt"]) if q_cnt_row else 0

        if fail_b == 0 and done_b == total_b:
            final_status = "ready"
            err_msg = None
        elif done_b > 0:
            final_status = "partial_failed"
            err_msg = f"有 {fail_b} 个批次生成失败，可点击继续生成补全"
        else:
            final_status = "failed"
            err_msg = "所有出题批次均生成失败，请检查模型配置后重试"

        await conn.execute(
            """
            UPDATE quiz_sets
            SET status = ?, total_count = ?, completed_batches = ?, total_batches = ?, error_message = ?
            WHERE id = ?
            """,
            (final_status, q_cnt, done_b, total_b, err_msg, quiz_set_id),
        )
        await conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now_end, conversation_id),
        )
        await conn.commit()


def spawn_quiz_execution(quiz_set_id: str, conversation_id: str) -> None:
    """Launch background execution for pending/failed batches of a quiz set."""
    task = asyncio.create_task(_execute_pending_batches(quiz_set_id, conversation_id))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
