"""Quiz set retrieval, non-blocking answer submission, and grading retry."""

import json
import uuid

from fastapi import APIRouter, HTTPException
from loguru import logger

from api.grading_worker import grading_worker
from api.models import (
    QuestionAttemptResponse,
    QuestionDetailResponse,
    QuizSetDetailResponse,
    QuizSetSummaryResponse,
    SubmitAnswerRequest,
    SubmitAnswerResponse,
)
from api.quiz_service import spawn_quiz_resume
from doc2drill.database import get_connection, utc_now_iso
from doc2drill.exceptions import Doc2DrillError, InvalidInputError, NotFoundError

router = APIRouter()


@router.get("/quiz-sets/{quiz_set_id}", response_model=QuizSetDetailResponse)
async def get_quiz_set(quiz_set_id: str) -> QuizSetDetailResponse:
    """Fetch a quiz set with all questions and their latest grading state."""
    try:
        async with get_connection() as conn:
            qs_cur = await conn.execute(
                """
                SELECT id, conversation_id, title, total_count, completed_batches, total_batches, status, error_message, created_at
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
                       q.stem, q.options, q.correct_answer, q.answer_hint, q.sort_order,
                       a.id AS attempt_id, a.user_answer, a.grading_status, a.verdict,
                       a.score, a.explanation, a.error_message AS attempt_error,
                       a.submitted_at, a.graded_at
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
            attempt = QuestionAttemptResponse(
                id=r["attempt_id"] or "",
                question_id=r["id"],
                user_answer=json.loads(r["user_answer"])
                if r["user_answer"] is not None
                else None,
                grading_status=r["grading_status"] or "unanswered",
                verdict=r["verdict"],
                score=r["score"],
                explanation=r["explanation"],
                error_message=r["attempt_error"],
                submitted_at=r["submitted_at"],
                graded_at=r["graded_at"],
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
    """Persist user answer immediately and enqueue an async grading job."""
    try:
        now = utc_now_iso()
        serialized_answer = json.dumps(payload.user_answer, ensure_ascii=False)
        async with get_connection() as conn:
            cur = await conn.execute(
                """
                SELECT id FROM question_attempts
                WHERE question_id = ? AND quiz_set_id = ?
                """,
                (question_id, quiz_set_id),
            )
            attempt = await cur.fetchone()
            if not attempt:
                raise NotFoundError("题目记录不存在")

            attempt_id = attempt["id"]
            await conn.execute(
                """
                UPDATE question_attempts
                SET user_answer = ?,
                    grading_status = 'queued',
                    verdict = NULL,
                    score = NULL,
                    explanation = NULL,
                    error_message = NULL,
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
                    SELECT id, conversation_id, title, total_count, completed_batches, total_batches, status, error_message, created_at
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

        spawn_quiz_resume(quiz_set_id, qs_row["conversation_id"])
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
