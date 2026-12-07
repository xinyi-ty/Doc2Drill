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
from src.quiz.grader import try_local_grade
from src.quiz.grading_worker import grading_worker
from src.quiz.schemas import (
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
from src.quiz.service import spawn_quiz_execution
from src.review.exporter import build_quiz_set_markdown
from src.review.weakness import apply_mastery_update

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
