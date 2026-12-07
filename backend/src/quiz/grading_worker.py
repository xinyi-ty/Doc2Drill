"""Persistent SQLite-backed concurrent worker for Agent 3 grading jobs."""

import asyncio
import json
import random
from typing import Any, Optional

from loguru import logger

from src.core.config import get_project_config
from src.core.database import get_connection, utc_now_iso
from src.core.exceptions import (
    AuthenticationError,
    ConfigurationError,
    InvalidInputError,
)
from src.quiz.grader import grade_attempt
from src.review.weakness import apply_mastery_update


class GradingWorker:
    """Async background worker pool with bounded concurrency and exponential backoff."""

    def __init__(self) -> None:
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._in_flight: set[asyncio.Task[None]] = set()
        self._claim_lock = asyncio.Lock()

    def start(self) -> None:
        """Start the background worker dispatcher loop."""
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop())
            logger.info("GradingWorker started")

    async def stop(self) -> None:
        """Signal the worker to stop and wait for active grading tasks."""
        self._stop_event.set()
        self._wake_event.set()
        if self._task is not None:
            await self._task
            self._task = None
        if self._in_flight:
            await asyncio.gather(*list(self._in_flight), return_exceptions=True)
        logger.info("GradingWorker stopped")

    def notify(self) -> None:
        """Wake the worker immediately when a new grading job is enqueued."""
        self._wake_event.set()

    async def _run_loop(self) -> None:
        cfg = get_project_config().grading_worker
        sem = asyncio.Semaphore(max(1, cfg.worker_concurrency))
        while not self._stop_event.is_set():
            claimed = await self._claim_next_job()
            if claimed is not None:
                await sem.acquire()
                task = asyncio.create_task(self._execute_with_sem(sem, claimed))
                self._in_flight.add(task)
                task.add_done_callback(self._in_flight.discard)
                continue

            self._wake_event.clear()
            poll_interval = get_project_config().grading_worker.poll_interval_sec
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=poll_interval)
            except asyncio.TimeoutError:
                pass

    async def _execute_with_sem(
        self, sem: asyncio.Semaphore, job: dict[str, Any]
    ) -> None:
        try:
            await self._run_job(job)
        finally:
            sem.release()

    async def _claim_next_job(self) -> Optional[dict[str, Any]]:
        async with self._claim_lock:
            async with get_connection() as conn:
                cursor = await conn.execute(
                    """
                    SELECT j.id AS job_id, j.attempt_id, j.question_id, j.retry_count,
                           a.user_answer, a.grading_source,
                           a.verdict AS existing_verdict, a.score AS existing_score,
                           q.quiz_set_id, qs.conversation_id,
                           q.module_id, q.source_chunk_ids,
                           q.question_type, q.stem, q.options,
                           q.correct_answer, q.answer_hint, q.rubric_points
                    FROM grading_jobs j
                    JOIN question_attempts a ON a.id = j.attempt_id
                    JOIN questions q ON q.id = j.question_id
                    JOIN quiz_sets qs ON qs.id = q.quiz_set_id
                    WHERE j.status = 'queued'
                    ORDER BY j.created_at ASC
                    LIMIT 1
                    """
                )
                row = await cursor.fetchone()
                if not row:
                    return None

                job = dict(row)
                now = utc_now_iso()
                await conn.execute(
                    "UPDATE grading_jobs SET status = 'running', updated_at = ? WHERE id = ?",
                    (now, job["job_id"]),
                )
                await conn.execute(
                    "UPDATE question_attempts SET grading_status = 'grading' WHERE id = ?",
                    (job["attempt_id"],),
                )
                await conn.commit()
                return job

    async def _process_next_job(self) -> bool:
        """Process a single queued job synchronously (used by unit tests)."""
        job = await self._claim_next_job()
        if job is None:
            return False
        await self._run_job(job)
        return True

    async def _run_job(self, job: dict[str, Any]) -> None:
        cfg = get_project_config().grading_worker
        try:
            options = json.loads(job["options"]) if job["options"] else None
            correct_answer = json.loads(job["correct_answer"])
            user_answer = json.loads(job["user_answer"]) if job["user_answer"] else ""
            rubric_points = (
                json.loads(job["rubric_points"]) if job.get("rubric_points") else None
            )
            source_chunk_ids = (
                json.loads(job["source_chunk_ids"])
                if job.get("source_chunk_ids")
                else []
            )

            result = await grade_attempt(
                question_type=job["question_type"],
                stem=job["stem"],
                options=options,
                correct_answer=correct_answer,
                answer_hint=job["answer_hint"],
                user_answer=user_answer,
                rubric_points=rubric_points,
                source_chunk_ids=source_chunk_ids,
                module_id=job.get("module_id"),
                usage_context={
                    "conversation_id": job["conversation_id"],
                    "quiz_set_id": job["quiz_set_id"],
                },
            )
            now = utc_now_iso()
            citations_json = (
                json.dumps(
                    [c.model_dump() for c in result.source_citations],
                    ensure_ascii=False,
                )
                if result.source_citations
                else None
            )
            lock_local_verdict = (
                job["question_type"] in ("single_choice", "multiple_choice")
                and job.get("grading_source") == "local_rule"
                and job.get("existing_verdict") in ("correct", "incorrect")
            )
            final_source = "local_rule" if lock_local_verdict else "llm"
            final_verdict = (
                str(job["existing_verdict"])
                if lock_local_verdict
                else result.verdict
            )
            final_score = (
                int(job["existing_score"])
                if (lock_local_verdict and job.get("existing_score") is not None)
                else result.score
            )
            async with get_connection() as conn:
                await conn.execute(
                    """
                    UPDATE question_attempts
                    SET grading_status = 'graded',
                        grading_source = ?,
                        verdict = ?,
                        score = ?,
                        explanation = ?,
                        hit_points = ?,
                        missed_points = ?,
                        used_tool_lookup = ?,
                        source_citations = ?,
                        error_message = NULL,
                        graded_at = ?
                    WHERE id = ?
                    """,
                    (
                        final_source,
                        final_verdict,
                        final_score,
                        result.explanation,
                        json.dumps(result.hit_points, ensure_ascii=False),
                        json.dumps(result.missed_points, ensure_ascii=False),
                        1 if result.used_tool_lookup else 0,
                        citations_json,
                        now,
                        job["attempt_id"],
                    ),
                )
                await conn.execute(
                    "UPDATE grading_jobs SET status = 'done', updated_at = ? WHERE id = ?",
                    (now, job["job_id"]),
                )
                await apply_mastery_update(
                    conn,
                    conversation_id=str(job["conversation_id"]),
                    attempt_id=str(job["attempt_id"]),
                    module_id=job.get("module_id"),
                    source_chunk_ids=source_chunk_ids,
                    verdict=final_verdict,
                    score=final_score,
                    tested_at=now,
                )
                await conn.commit()
        except Exception as exc:
            logger.error(f"Grading job {job['job_id']} failed: {exc}")
            now = utc_now_iso()
            retry_count = int(job["retry_count"])
            non_retryable = isinstance(
                exc, (AuthenticationError, ConfigurationError, InvalidInputError)
            )
            if not non_retryable and retry_count < cfg.max_auto_retries:
                delay = cfg.retry_base_delay_sec * (2**retry_count) + random.uniform(
                    0, 0.5
                )
                await asyncio.sleep(delay)
                async with get_connection() as conn:
                    await conn.execute(
                        """
                        UPDATE grading_jobs
                        SET status = 'queued', retry_count = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (retry_count + 1, utc_now_iso(), job["job_id"]),
                    )
                    await conn.execute(
                        "UPDATE question_attempts SET grading_status = 'queued' WHERE id = ?",
                        (job["attempt_id"],),
                    )
                    await conn.commit()
                self.notify()
            else:
                async with get_connection() as conn:
                    await conn.execute(
                        "UPDATE grading_jobs SET status = 'failed', updated_at = ? WHERE id = ?",
                        (now, job["job_id"]),
                    )
                    await conn.execute(
                        """
                        UPDATE question_attempts
                        SET grading_status = 'failed', error_message = ?
                        WHERE id = ?
                        """,
                        (str(exc), job["attempt_id"]),
                    )
                    await conn.commit()


grading_worker = GradingWorker()
