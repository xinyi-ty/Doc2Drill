"""Persistent SQLite-backed background worker for Agent 3 grading jobs."""

import asyncio
import json
from typing import Optional

from loguru import logger

from doc2drill.agents.grader import grade_attempt
from doc2drill.config import get_project_config
from doc2drill.database import get_connection, utc_now_iso


class GradingWorker:
    """Async background worker that processes queued grading jobs."""

    def __init__(self) -> None:
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None

    def start(self) -> None:
        """Start the background worker loop."""
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop())
            logger.info("GradingWorker started")

    async def stop(self) -> None:
        """Signal the worker to stop and wait for clean shutdown."""
        self._stop_event.set()
        self._wake_event.set()
        if self._task is not None:
            await self._task
            self._task = None
            logger.info("GradingWorker stopped")

    def notify(self) -> None:
        """Wake the worker immediately when a new grading job is enqueued."""
        self._wake_event.set()

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            processed = await self._process_next_job()
            if not processed:
                self._wake_event.clear()
                poll_interval = get_project_config().grading_worker.poll_interval_sec
                try:
                    await asyncio.wait_for(
                        self._wake_event.wait(), timeout=poll_interval
                    )
                except asyncio.TimeoutError:
                    pass

    async def _process_next_job(self) -> bool:
        async with get_connection() as conn:
            cursor = await conn.execute(
                """
                SELECT j.id AS job_id, j.attempt_id, j.question_id, j.retry_count,
                       a.user_answer, q.question_type, q.stem, q.options,
                       q.correct_answer, q.answer_hint
                FROM grading_jobs j
                JOIN question_attempts a ON a.id = j.attempt_id
                JOIN questions q ON q.id = j.question_id
                WHERE j.status = 'queued'
                ORDER BY j.created_at ASC
                LIMIT 1
                """
            )
            row = await cursor.fetchone()
            if not row:
                return False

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

        try:
            options = json.loads(job["options"]) if job["options"] else None
            correct_answer = json.loads(job["correct_answer"])
            user_answer = json.loads(job["user_answer"]) if job["user_answer"] else ""

            result = await grade_attempt(
                question_type=job["question_type"],
                stem=job["stem"],
                options=options,
                correct_answer=correct_answer,
                answer_hint=job["answer_hint"],
                user_answer=user_answer,
            )
            now = utc_now_iso()
            async with get_connection() as conn:
                await conn.execute(
                    """
                    UPDATE question_attempts
                    SET grading_status = 'graded',
                        verdict = ?,
                        score = ?,
                        explanation = ?,
                        error_message = NULL,
                        graded_at = ?
                    WHERE id = ?
                    """,
                    (
                        result.verdict,
                        result.score,
                        result.explanation,
                        now,
                        job["attempt_id"],
                    ),
                )
                await conn.execute(
                    "UPDATE grading_jobs SET status = 'done', updated_at = ? WHERE id = ?",
                    (now, job["job_id"]),
                )
                await conn.commit()
        except Exception as exc:
            logger.error(f"Grading job {job['job_id']} failed: {exc}")
            now = utc_now_iso()
            retry_count = int(job["retry_count"])
            max_retries = get_project_config().grading_worker.max_auto_retries
            async with get_connection() as conn:
                if retry_count < max_retries:
                    await conn.execute(
                        """
                        UPDATE grading_jobs
                        SET status = 'queued', retry_count = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (retry_count + 1, now, job["job_id"]),
                    )
                    await conn.execute(
                        "UPDATE question_attempts SET grading_status = 'queued' WHERE id = ?",
                        (job["attempt_id"],),
                    )
                else:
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

        return True


grading_worker = GradingWorker()
