"""Quiz set retrieval, differentiated answer submission, resume, and Markdown export."""

import json
import uuid
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from loguru import logger

from src.core.config import get_project_config
from src.core.database import get_connection, utc_now_iso
from src.core.exceptions import Doc2DrillError, InvalidInputError, NotFoundError
from src.documents.parsers import chunk_document
from src.planning.agent import ModuleAllocation, QuizDispatchPlan
from src.quiz.grader import try_local_grade
from src.quiz.grading_worker import grading_worker
from src.quiz.schemas import (
    DirectDispatchQuizRequest,
    DirectDispatchQuizResponse,
    LocalExportResponse,
    QuestionAttemptResponse,
    QuestionDetailResponse,
    QuizReviewLogResponse,
    QuizReviewSummaryResponse,
    QuizSetDetailResponse,
    QuizSetSummaryResponse,
    RubricPointResponse,
    SourceCitationResponse,
    SubmitAnswerRequest,
    SubmitAnswerResponse,
)
from src.quiz.service import create_batches_for_plan, spawn_quiz_execution
from src.review.exporter import build_quiz_set_markdown
from src.review.weakness import apply_mastery_update, compute_adaptive_allocation

router = APIRouter()


@router.get("/quiz-sets/{quiz_set_id}", response_model=QuizSetDetailResponse)
async def get_quiz_set(quiz_set_id: str) -> QuizSetDetailResponse:
    """Fetch a quiz set with all questions and their latest grading state."""
    try:
        async with get_connection() as conn:
            qs_cur = await conn.execute(
                """
                SELECT id, conversation_id, title, total_count, completed_batches, total_batches,
                       review_rejected_count, review_discarded_count, recommendation_note, status, error_message, created_at
                FROM quiz_sets WHERE id = ?
                """,
                (quiz_set_id,),
            )
            qs_row = await qs_cur.fetchone()
            if not qs_row:
                raise NotFoundError("题集不存在")

            q_cur = await conn.execute(
                """
                SELECT q.id, q.quiz_set_id, q.module_id, q.module_title, q.question_type,
                       q.stem, q.options, q.correct_answer, q.answer_hint, q.rubric_points, q.sort_order,
                       a.id AS attempt_id, a.user_answer, a.grading_status, a.grading_source,
                       a.verdict, a.score, a.explanation, a.hit_points, a.missed_points,
                       a.used_tool_lookup, a.source_citations,
                       a.error_message AS attempt_error, a.submitted_at, a.graded_at
                FROM questions q
                LEFT JOIN question_attempts a ON a.question_id = q.id
                WHERE q.quiz_set_id = ?
                ORDER BY q.sort_order ASC
                """,
                (quiz_set_id,),
            )
            rows = await q_cur.fetchall()

        questions: list[QuestionDetailResponse] = []
        for r in rows:
            citations = (
                [SourceCitationResponse(**c) for c in json.loads(r["source_citations"])]
                if r["source_citations"]
                else []
            )
            attempt = QuestionAttemptResponse(
                id=r["attempt_id"] or "",
                question_id=r["id"],
                user_answer=json.loads(r["user_answer"])
                if r["user_answer"] is not None
                else None,
                grading_status=r["grading_status"] or "unanswered",
                grading_source=r["grading_source"] or "llm",
                verdict=r["verdict"],
                score=r["score"],
                explanation=r["explanation"],
                hit_points=json.loads(r["hit_points"]) if r["hit_points"] else [],
                missed_points=json.loads(r["missed_points"])
                if r["missed_points"]
                else [],
                used_tool_lookup=bool(r["used_tool_lookup"]),
                source_citations=citations,
                error_message=r["attempt_error"],
                submitted_at=r["submitted_at"],
                graded_at=r["graded_at"],
            )
            rubric = (
                [RubricPointResponse(**rp) for rp in json.loads(r["rubric_points"])]
                if r["rubric_points"]
                else None
            )
            questions.append(
                QuestionDetailResponse(
                    id=r["id"],
                    quiz_set_id=r["quiz_set_id"],
                    module_id=r["module_id"],
                    module_title=r["module_title"],
                    question_type=r["question_type"],
                    stem=r["stem"],
                    options=json.loads(r["options"]) if r["options"] else None,
                    correct_answer=json.loads(r["correct_answer"]),
                    answer_hint=r["answer_hint"],
                    rubric_points=rubric,
                    sort_order=r["sort_order"],
                    attempt=attempt,
                )
            )

        return QuizSetDetailResponse(
            quiz_set=QuizSetSummaryResponse(**dict(qs_row)),
            questions=questions,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to fetch quiz set {quiz_set_id}: {exc}")
        raise HTTPException(status_code=500, detail="获取题集失败")


@router.post(
    "/quiz-sets/{quiz_set_id}/questions/{question_id}/submit",
    response_model=SubmitAnswerResponse,
)
async def submit_answer(
    quiz_set_id: str, question_id: str, payload: SubmitAnswerRequest
) -> SubmitAnswerResponse:
    """Persist user answer with differentiated local rule check and async Agent 3 dispatch."""
    try:
        now = utc_now_iso()
        serialized_answer = json.dumps(payload.user_answer, ensure_ascii=False)
        async with get_connection() as conn:
            cur = await conn.execute(
                """
                SELECT a.id AS attempt_id, q.question_type, q.correct_answer,
                       q.module_id, q.source_chunk_ids, qs.conversation_id
                FROM question_attempts a
                JOIN questions q ON q.id = a.question_id
                JOIN quiz_sets qs ON qs.id = q.quiz_set_id
                WHERE a.question_id = ? AND a.quiz_set_id = ?
                """,
                (question_id, quiz_set_id),
            )
            row = await cur.fetchone()
            if not row:
                raise NotFoundError("题目记录不存在")

            attempt_id = row["attempt_id"]
            q_type = row["question_type"]
            correct_answer = json.loads(row["correct_answer"])
            local_result = try_local_grade(q_type, correct_answer, payload.user_answer)

            if local_result is not None and local_result[0] is True:
                # Zero-cost local match for correct choice or exact fill_blank.
                await conn.execute(
                    """
                    UPDATE question_attempts
                    SET user_answer = ?,
                        grading_status = 'graded',
                        grading_source = 'local_rule',
                        verdict = 'correct',
                        score = 100,
                        explanation = ?,
                        hit_points = NULL,
                        missed_points = NULL,
                        error_message = NULL,
                        mastery_synced = 0,
                        submitted_at = ?,
                        graded_at = ?
                    WHERE id = ?
                    """,
                    (serialized_answer, local_result[1], now, now, attempt_id),
                )
                await apply_mastery_update(
                    conn,
                    conversation_id=str(row["conversation_id"]),
                    attempt_id=str(attempt_id),
                    module_id=row["module_id"],
                    source_chunk_ids=json.loads(row["source_chunk_ids"] or "[]"),
                    verdict="correct",
                    score=100,
                    tested_at=now,
                )
                await conn.commit()
                return SubmitAnswerResponse(
                    question_id=question_id,
                    grading_status="graded",
                    grading_source="local_rule",
                    verdict="correct",
                    score=100,
                    explanation=local_result[1],
                    submitted_at=now,
                )

            if local_result is not None and local_result[0] is False:
                # Choice mismatch: immediately mark incorrect and auto-enqueue Agent 3 explanation.
                await conn.execute(
                    """
                    UPDATE question_attempts
                    SET user_answer = ?,
                        grading_status = 'queued',
                        grading_source = 'local_rule',
                        verdict = 'incorrect',
                        score = 0,
                        explanation = ?,
                        hit_points = NULL,
                        missed_points = NULL,
                        error_message = NULL,
                        mastery_synced = 0,
                        submitted_at = ?,
                        graded_at = NULL
                    WHERE id = ?
                    """,
                    (serialized_answer, local_result[1], now, attempt_id),
                )
                await conn.execute(
                    """
                    INSERT INTO grading_jobs (id, attempt_id, question_id, status, retry_count, created_at, updated_at)
                    VALUES (?, ?, ?, 'queued', 0, ?, ?)
                    """,
                    (str(uuid.uuid4()), attempt_id, question_id, now, now),
                )
                await conn.commit()
                grading_worker.notify()
                return SubmitAnswerResponse(
                    question_id=question_id,
                    grading_status="queued",
                    grading_source="local_rule",
                    verdict="incorrect",
                    score=0,
                    explanation=local_result[1],
                    submitted_at=now,
                )

            # Non-exact fill_blank or short_answer: enqueue full Agent 3 grading.
            await conn.execute(
                """
                UPDATE question_attempts
                SET user_answer = ?,
                    grading_status = 'queued',
                    grading_source = 'llm',
                    verdict = NULL,
                    score = NULL,
                    explanation = NULL,
                    hit_points = NULL,
                    missed_points = NULL,
                    error_message = NULL,
                    mastery_synced = 0,
                    submitted_at = ?,
                    graded_at = NULL
                WHERE id = ?
                """,
                (serialized_answer, now, attempt_id),
            )
            await conn.execute(
                """
                INSERT INTO grading_jobs (id, attempt_id, question_id, status, retry_count, created_at, updated_at)
                VALUES (?, ?, ?, 'queued', 0, ?, ?)
                """,
                (str(uuid.uuid4()), attempt_id, question_id, now, now),
            )
            await conn.commit()

        grading_worker.notify()
        return SubmitAnswerResponse(
            question_id=question_id,
            grading_status="queued",
            grading_source="llm",
            submitted_at=now,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to submit answer: {exc}")
        raise HTTPException(status_code=500, detail="提交作答失败")


@router.post(
    "/quiz-sets/{quiz_set_id}/questions/{question_id}/explain",
    response_model=SubmitAnswerResponse,
)
async def explain_question(quiz_set_id: str, question_id: str) -> SubmitAnswerResponse:
    """On-demand async Agent 3 explanation for a locally graded question."""
    try:
        now = utc_now_iso()
        async with get_connection() as conn:
            attempt = await (
                await conn.execute(
                    """
                    SELECT id, grading_status, verdict, score, submitted_at
                    FROM question_attempts
                    WHERE question_id = ? AND quiz_set_id = ?
                    """,
                    (question_id, quiz_set_id),
                )
            ).fetchone()
            if not attempt:
                raise NotFoundError("题目记录不存在")
            if attempt["grading_status"] == "unanswered":
                raise InvalidInputError("请先作答后再生成解析")

            await conn.execute(
                """
                UPDATE question_attempts
                SET grading_status = 'queued', error_message = NULL
                WHERE id = ?
                """,
                (attempt["id"],),
            )
            await conn.execute(
                """
                INSERT INTO grading_jobs (id, attempt_id, question_id, status, retry_count, created_at, updated_at)
                VALUES (?, ?, ?, 'queued', 0, ?, ?)
                """,
                (str(uuid.uuid4()), attempt["id"], question_id, now, now),
            )
            await conn.commit()

        grading_worker.notify()
        return SubmitAnswerResponse(
            question_id=question_id,
            grading_status="queued",
            grading_source="llm",
            verdict=attempt["verdict"],
            score=attempt["score"],
            submitted_at=attempt["submitted_at"] or now,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to trigger explanation: {exc}")
        raise HTTPException(status_code=500, detail="请求生成解析失败")


@router.post(
    "/quiz-sets/{quiz_set_id}/questions/{question_id}/retry-grade",
    response_model=SubmitAnswerResponse,
)
async def retry_grade(quiz_set_id: str, question_id: str) -> SubmitAnswerResponse:
    """Re-enqueue a failed grading job."""
    try:
        now = utc_now_iso()
        async with get_connection() as conn:
            cur = await conn.execute(
                """
                SELECT id, grading_status, submitted_at
                FROM question_attempts
                WHERE question_id = ? AND quiz_set_id = ?
                """,
                (question_id, quiz_set_id),
            )
            attempt = await cur.fetchone()
            if not attempt:
                raise NotFoundError("题目记录不存在")
            if attempt["grading_status"] != "failed":
                raise InvalidInputError("仅支持对批改失败的题目发起重试")

            attempt_id = attempt["id"]
            await conn.execute(
                """
                UPDATE question_attempts
                SET grading_status = 'queued', error_message = NULL
                WHERE id = ?
                """,
                (attempt_id,),
            )
            await conn.execute(
                """
                INSERT INTO grading_jobs (id, attempt_id, question_id, status, retry_count, created_at, updated_at)
                VALUES (?, ?, ?, 'queued', 0, ?, ?)
                """,
                (str(uuid.uuid4()), attempt_id, question_id, now, now),
            )
            await conn.commit()

        grading_worker.notify()
        return SubmitAnswerResponse(
            question_id=question_id,
            grading_status="queued",
            submitted_at=attempt["submitted_at"] or now,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to retry grading: {exc}")
        raise HTTPException(status_code=500, detail="重新批改失败")


@router.post("/quiz-sets/{quiz_set_id}/resume", response_model=QuizSetSummaryResponse)
async def resume_quiz_set(quiz_set_id: str) -> QuizSetSummaryResponse:
    """Resume a partial_failed or failed quiz set from incomplete batches."""
    try:
        now = utc_now_iso()
        async with get_connection() as conn:
            qs_row = await (
                await conn.execute(
                    """
                    SELECT id, conversation_id, title, total_count, completed_batches, total_batches,
                           review_rejected_count, review_discarded_count, recommendation_note, status, error_message, created_at
                    FROM quiz_sets WHERE id = ?
                    """,
                    (quiz_set_id,),
                )
            ).fetchone()
            if not qs_row:
                raise NotFoundError("题集不存在")
            if qs_row["status"] == "generating":
                raise InvalidInputError("该题集正在生成中")
            if qs_row["status"] == "ready":
                return QuizSetSummaryResponse(**dict(qs_row))

            await conn.execute(
                """
                UPDATE quiz_batches
                SET status = 'pending', error_message = NULL, updated_at = ?
                WHERE quiz_set_id = ? AND status IN ('failed', 'running')
                """,
                (now, quiz_set_id),
            )
            await conn.execute(
                """
                UPDATE quiz_sets
                SET status = 'generating', error_message = NULL
                WHERE id = ?
                """,
                (quiz_set_id,),
            )
            await conn.commit()

        spawn_quiz_execution(quiz_set_id, qs_row["conversation_id"])
        return QuizSetSummaryResponse(
            id=qs_row["id"],
            conversation_id=qs_row["conversation_id"],
            title=qs_row["title"],
            total_count=qs_row["total_count"],
            completed_batches=qs_row["completed_batches"],
            total_batches=qs_row["total_batches"],
            status="generating",
            error_message=None,
            created_at=qs_row["created_at"],
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to resume quiz set {quiz_set_id}: {exc}")
        raise HTTPException(status_code=500, detail="断点续传失败")


@router.get("/quiz-sets/{quiz_set_id}/export")
async def export_quiz_set_markdown(
    quiz_set_id: str, scope: str = Query("all", pattern="^(all|wrong)$")
) -> Response:
    """Download quiz set questions or wrong questions as a Markdown file."""
    try:
        md_content, filename, _ = await build_quiz_set_markdown(quiz_set_id, scope)
        encoded = quote(filename)
        return Response(
            content=md_content.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to export quiz set {quiz_set_id}: {exc}")
        raise HTTPException(status_code=500, detail="导出 Markdown 失败")


@router.post("/quiz-sets/{quiz_set_id}/export-local", response_model=LocalExportResponse)
async def export_quiz_set_local(
    quiz_set_id: str, scope: str = Query("all", pattern="^(all|wrong)$")
) -> LocalExportResponse:
    """Save quiz set Markdown file to the configured local export directory."""
    try:
        md_content, filename, count = await build_quiz_set_markdown(quiz_set_id, scope)
        export_dir = get_project_config().export.resolve_dir()
        export_dir.mkdir(parents=True, exist_ok=True)
        target_path = export_dir / filename
        target_path.write_text(md_content, encoding="utf-8")
        return LocalExportResponse(
            file_path=str(target_path), filename=filename, question_count=count
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to save local export for {quiz_set_id}: {exc}")
        raise HTTPException(status_code=500, detail="保存本地 Markdown 失败")


@router.get("/quiz-sets/{quiz_set_id}/review-logs", response_model=QuizReviewSummaryResponse)
async def get_quiz_review_logs(quiz_set_id: str) -> QuizReviewSummaryResponse:
    """Fetch Generator-Critic review and revision logs for a quiz set."""
    try:
        async with get_connection() as conn:
            qs_row = await (
                await conn.execute(
                    "SELECT id, review_rejected_count, review_discarded_count FROM quiz_sets WHERE id = ?",
                    (quiz_set_id,),
                )
            ).fetchone()
            if not qs_row:
                raise NotFoundError("题集不存在")

            cur = await conn.execute(
                """
                SELECT id, module_title, revision_round, question_stem, passed,
                       rejection_reason, action_taken, created_at
                FROM quiz_review_logs
                WHERE quiz_set_id = ?
                ORDER BY created_at ASC, revision_round ASC
                """,
                (quiz_set_id,),
            )
            rows = [dict(r) for r in await cur.fetchall()]

        return QuizReviewSummaryResponse(
            quiz_set_id=quiz_set_id,
            rejected_count=int(qs_row["review_rejected_count"] or 0),
            discarded_count=int(qs_row["review_discarded_count"] or 0),
            logs=[
                QuizReviewLogResponse(
                    id=r["id"],
                    module_title=r["module_title"],
                    revision_round=int(r["revision_round"]),
                    question_stem=r["question_stem"],
                    passed=bool(r["passed"]),
                    rejection_reason=r["rejection_reason"],
                    action_taken=r["action_taken"],
                    created_at=r["created_at"],
                )
                for r in rows
            ],
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to fetch review logs for {quiz_set_id}: {exc}")
        raise HTTPException(status_code=500, detail="获取质检日志失败")


@router.post(
    "/conversations/{conversation_id}/quiz-sets/dispatch",
    response_model=DirectDispatchQuizResponse,
)
async def dispatch_quiz_direct(
    conversation_id: str, payload: DirectDispatchQuizRequest
) -> DirectDispatchQuizResponse:
    """Persist dsh-planned modules (or reuse existing modules) and dispatch Agent 2."""
    try:
        has_modules = bool(payload.modules)
        has_allocations = bool(payload.allocations)
        if has_modules == has_allocations:
            raise InvalidInputError(
                "请二选一提供 modules（首次出题）或 allocations（复用已有模块），不能同时提供或同时为空"
            )

        cfg = get_project_config()
        now = utc_now_iso()
        allocations: list[ModuleAllocation] = []
        recommendation_note = ""
        adaptive_mode = payload.adaptive_mode

        async with get_connection() as conn:
            conv_row = await (
                await conn.execute(
                    "SELECT id FROM conversations WHERE id = ?", (conversation_id,)
                )
            ).fetchone()
            if not conv_row:
                raise NotFoundError("对话不存在")

            if payload.modules:
                new_chars = sum(len(m.content.strip()) for m in payload.modules)
                existing_row = await (
                    await conn.execute(
                        "SELECT COALESCE(SUM(char_count), 0) AS total FROM documents WHERE conversation_id = ?",
                        (conversation_id,),
                    )
                ).fetchone()
                existing_chars = int(existing_row["total"]) if existing_row else 0
                max_chars = cfg.documents.max_conversation_chars
                if existing_chars + new_chars > max_chars:
                    raise InvalidInputError(
                        f"对话资料总字数将超出上限（{existing_chars + new_chars} / {max_chars} 字）"
                    )

                order_row = await (
                    await conn.execute(
                        "SELECT COALESCE(MAX(sort_order), -1) AS max_order FROM knowledge_modules WHERE conversation_id = ?",
                        (conversation_id,),
                    )
                ).fetchone()
                next_order = int(order_row["max_order"]) + 1 if order_row else 0

                for idx, mod in enumerate(payload.modules):
                    text = mod.content.strip()
                    title = mod.title.strip()
                    doc_id = str(uuid.uuid4())
                    await conn.execute(
                        """
                        INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, doc_summary, char_count, created_at)
                        VALUES (?, ?, ?, 'study_material', ?, ?, ?, ?)
                        """,
                        (
                            doc_id,
                            conversation_id,
                            f"{title}.md",
                            text,
                            mod.summary.strip() or text[:200],
                            len(text),
                            now,
                        ),
                    )
                    chunks = chunk_document(
                        text,
                        chunk_size=cfg.documents.chunk_size_chars,
                        overlap=cfg.documents.chunk_overlap_chars,
                    )
                    chunk_ids: list[str] = []
                    for ch in chunks:
                        chunk_id = str(uuid.uuid4())
                        chunk_ids.append(chunk_id)
                        await conn.execute(
                            """
                            INSERT INTO document_chunks
                            (id, document_id, conversation_id, chunk_index, heading_path, content_text, char_count, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                chunk_id,
                                doc_id,
                                conversation_id,
                                ch.chunk_index,
                                ch.heading_path or title,
                                ch.content_text,
                                ch.char_count,
                                now,
                            ),
                        )

                    module_id = str(uuid.uuid4())
                    await conn.execute(
                        """
                        INSERT INTO knowledge_modules
                        (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            module_id,
                            conversation_id,
                            title,
                            mod.summary.strip() or f"{title}（由 dsh 规划）",
                            json.dumps([doc_id], ensure_ascii=False),
                            json.dumps(chunk_ids, ensure_ascii=False),
                            next_order + idx,
                            now,
                        ),
                    )
                    allocations.append(
                        ModuleAllocation(
                            module_id=module_id,
                            module_title=title,
                            single_choice=mod.single_choice,
                            multiple_choice=mod.multiple_choice,
                            fill_blank=mod.fill_blank,
                            short_answer=mod.short_answer,
                            focus=mod.focus.strip(),
                        )
                    )

                await conn.execute(
                    """
                    UPDATE conversations
                    SET planning_status = 'ready', planning_error = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, conversation_id),
                )
            else:
                assert payload.allocations is not None
                mod_rows = await (
                    await conn.execute(
                        "SELECT id, title FROM knowledge_modules WHERE conversation_id = ?",
                        (conversation_id,),
                    )
                ).fetchall()
                mods_by_id = {str(r["id"]): str(r["title"]) for r in mod_rows}
                if not mods_by_id:
                    raise InvalidInputError("当前对话尚无已保存的知识模块，请改用 modules 参数传入模块")
                invalid_ids = [
                    a.module_id for a in payload.allocations if a.module_id not in mods_by_id
                ]
                if invalid_ids:
                    raise InvalidInputError(f"allocations 包含无效的 module_id: {invalid_ids}")
                for a in payload.allocations:
                    allocations.append(
                        ModuleAllocation(
                            module_id=a.module_id,
                            module_title=mods_by_id[a.module_id],
                            single_choice=a.single_choice,
                            multiple_choice=a.multiple_choice,
                            fill_blank=a.fill_blank,
                            short_answer=a.short_answer,
                            focus=a.focus.strip(),
                        )
                    )

            total_count = sum(a.total for a in allocations)
            min_q = cfg.quiz_generation.min_questions
            max_q = cfg.quiz_generation.max_questions
            if total_count < min_q or total_count > max_q:
                raise InvalidInputError(
                    f"总题量 {total_count} 超出允许范围（{min_q} ~ {max_q}）"
                )

            await conn.commit()

        if adaptive_mode and len(allocations) > 1:
            quota = await compute_adaptive_allocation(
                conversation_id,
                total_count,
                allowed_module_ids=[a.module_id for a in allocations],
            )
            if quota.get("is_effective") and quota.get("module_allocations"):
                target_by_id = {
                    str(m["module_id"]): int(m["count"])
                    for m in quota["module_allocations"]
                }
                for idx, alloc in enumerate(allocations):
                    new_total = target_by_id.get(alloc.module_id)
                    if new_total is not None and new_total >= 0 and alloc.total > 0:
                        ratio = new_total / alloc.total
                        sc = round(alloc.single_choice * ratio)
                        mc = round(alloc.multiple_choice * ratio)
                        fb = round(alloc.fill_blank * ratio)
                        sa = max(0, new_total - sc - mc - fb)
                        allocations[idx] = ModuleAllocation(
                            module_id=alloc.module_id,
                            module_title=alloc.module_title,
                            single_choice=sc,
                            multiple_choice=mc,
                            fill_blank=fb,
                            short_answer=sa,
                            focus=alloc.focus,
                        )
                recommendation_note = f"自适应配比（{sum(a.total for a in allocations)}题）"

        plan = QuizDispatchPlan(
            title=payload.title.strip(),
            style_notes=payload.style_notes.strip(),
            adaptive_mode=adaptive_mode,
            allocations=allocations,
        )
        total_count = sum(a.total for a in plan.allocations)
        quiz_set_id = str(uuid.uuid4())
        async with get_connection() as conn:
            await conn.execute(
                """
                INSERT INTO quiz_sets
                (id, conversation_id, title, total_count, completed_batches, total_batches,
                 style_notes, is_adaptive, recommendation_note, status, created_at)
                VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?, 'generating', ?)
                """,
                (
                    quiz_set_id,
                    conversation_id,
                    plan.title,
                    total_count,
                    plan.style_notes,
                    1 if plan.adaptive_mode else 0,
                    recommendation_note,
                    now,
                ),
            )
            await conn.execute(
                """
                INSERT INTO messages (id, conversation_id, role, content, message_type, quiz_set_id, created_at)
                VALUES (?, ?, 'assistant', ?, 'quiz_card', ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    conversation_id,
                    f"已为你派发出题任务：**{plan.title}**（共 {total_count} 题），点击下方卡片即可开始作答。",
                    quiz_set_id,
                    now,
                ),
            )
            await conn.commit()

        total_batches = await create_batches_for_plan(quiz_set_id, plan)
        spawn_quiz_execution(quiz_set_id, conversation_id)

        return DirectDispatchQuizResponse(
            quiz_set_id=quiz_set_id,
            conversation_id=conversation_id,
            title=plan.title,
            total_count=total_count,
            total_batches=total_batches,
            status="generating",
            adaptive_mode=plan.adaptive_mode,
            recommendation_note=recommendation_note,
            frontend_url=f"http://localhost:3000/?conversationId={conversation_id}&quizSetId={quiz_set_id}",
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to dispatch direct quiz: {exc}")
        raise HTTPException(status_code=500, detail="直接派发出题失败")
