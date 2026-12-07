"""Stage 1 tests for EWMA knowledge_mastery persistence, idempotency, and backfill."""

import json
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from src.core.database import get_connection, init_db, set_db_path, utc_now_iso
from src.main import app
from src.quiz.grader import GradingOutput
from src.quiz.grading_worker import GradingWorker
from src.review.weakness import (
    apply_mastery_update,
    build_weakness_profile,
    load_valid_mastery_map,
)


@pytest.fixture()
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide isolated SQLite DB for Stage 1 mastery tests."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    set_db_path(tmp_path / "test_mastery.db")
    await init_db()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _seed_conversation_and_quiz(
    *,
    num_questions: int = 1,
    question_type: str = "single_choice",
    chunk_ids: list[str] | None = None,
) -> tuple[str, str, str, list[str]]:
    conv_id = str(uuid.uuid4())
    mod_id = str(uuid.uuid4())
    qs_id = str(uuid.uuid4())
    q_ids = [str(uuid.uuid4()) for _ in range(num_questions)]
    cids = chunk_ids or ["chunk_1", "chunk_2"]
    now = utc_now_iso()

    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "EWMA Test", now, now),
        )
        await conn.execute(
            """
            INSERT INTO knowledge_modules (
                id, conversation_id, title, summary, source_doc_ids,
                source_chunk_ids, sort_order, created_at
            )
            VALUES (?, ?, ?, ?, '[]', ?, 0, ?)
            """,
            (mod_id, conv_id, "模块A", "摘要", json.dumps(cids), now),
        )
        await conn.execute(
            """
            INSERT INTO quiz_sets (
                id, conversation_id, title, total_count, completed_batches,
                total_batches, status, created_at
            )
            VALUES (?, ?, ?, ?, 1, 1, 'ready', ?)
            """,
            (qs_id, conv_id, "测试题集", num_questions, now),
        )
        for idx, qid in enumerate(q_ids):
            await conn.execute(
                """
                INSERT INTO questions (
                    id, quiz_set_id, module_id, module_title, question_type,
                    stem, options, correct_answer, answer_hint,
                    source_chunk_ids, sort_order
                )
                VALUES (?, ?, ?, '模块A', ?, ?, ?, ?, '提示', ?, ?)
                """,
                (
                    qid,
                    qs_id,
                    mod_id,
                    question_type,
                    f"第{idx + 1}题",
                    json.dumps(["A", "B"]),
                    json.dumps("A"),
                    json.dumps(cids),
                    idx,
                ),
            )
            await conn.execute(
                """
                INSERT INTO question_attempts (
                    id, question_id, quiz_set_id, grading_status
                )
                VALUES (?, ?, ?, 'unanswered')
                """,
                (str(uuid.uuid4()), qid, qs_id),
            )
        await conn.commit()
    return conv_id, mod_id, qs_id, q_ids


async def test_ewma_convergence_and_annealing(client: AsyncClient) -> None:
    """Repeated errors pull mastery down, and consecutive corrects anneal it back up."""
    conv_id, mod_id, qs_id, q_ids = await _seed_conversation_and_quiz(num_questions=6)

    for idx in range(3):
        async with get_connection() as conn:
            cur = await conn.execute(
                "SELECT id FROM question_attempts WHERE question_id = ?", (q_ids[idx],)
            )
            att_id = str((await cur.fetchone())["id"])
            await apply_mastery_update(
                conn,
                conversation_id=conv_id,
                attempt_id=att_id,
                module_id=mod_id,
                source_chunk_ids=["chunk_1"],
                verdict="incorrect",
                score=0,
                tested_at=f"2026-12-07T10:0{idx}:00+00:00",
            )
            await conn.commit()

    mastery = await load_valid_mastery_map(conv_id)
    mod_state = mastery["module"][mod_id]
    assert mod_state["mastery_score"] == 0.0
    assert mod_state["attempt_count"] == 3
    assert mod_state["wrong_count"] == 3
    assert mod_state["consecutive_wrong"] == 3

    scores: list[float] = []
    for idx in range(3, 6):
        res = await client.post(
            f"/api/quiz-sets/{qs_id}/questions/{q_ids[idx]}/submit",
            json={"user_answer": "A"},
        )
        assert res.status_code == 200
        mastery = await load_valid_mastery_map(conv_id)
        scores.append(float(mastery["module"][mod_id]["mastery_score"]))

    assert scores[0] < scores[1] < scores[2]
    assert scores[2] > 0.8
    final_state = (await load_valid_mastery_map(conv_id))["module"][mod_id]
    assert final_state["attempt_count"] == 6
    assert final_state["wrong_count"] == 3
    assert final_state["consecutive_wrong"] == 0


async def test_double_entry_idempotency_and_explain_skip(client: AsyncClient) -> None:
    """Wrong choice -> worker explanation -> /explain must only count once, resubmit counts twice."""
    conv_id, mod_id, qs_id, q_ids = await _seed_conversation_and_quiz(num_questions=1)
    qid = q_ids[0]

    # 1. Submit wrong choice (local_rule marks incorrect & queues Agent 3 explanation).
    res_wrong = await client.post(
        f"/api/quiz-sets/{qs_id}/questions/{qid}/submit",
        json={"user_answer": "B"},
    )
    assert res_wrong.status_code == 200
    assert res_wrong.json()["grading_status"] == "queued"

    # Before worker completes, mastery must not be double-counted early.
    pre_mastery = await load_valid_mastery_map(conv_id)
    assert mod_id not in pre_mastery["module"]

    worker = GradingWorker()
    fake_grade = GradingOutput(
        verdict="incorrect",
        score=0,
        explanation="解析说明",
        hit_points=[],
        missed_points=["关键定义"],
    )
    with patch("src.quiz.grading_worker.grade_attempt", new=AsyncMock(return_value=fake_grade)):
        processed = await worker._process_next_job()
        assert processed is True

    after_worker = await load_valid_mastery_map(conv_id)
    assert after_worker["module"][mod_id]["attempt_count"] == 1
    assert after_worker["module"][mod_id]["wrong_count"] == 1
    assert after_worker["module"][mod_id]["mastery_score"] == 0.0

    # 2. Trigger /explain on already-graded question: must NOT increment attempt_count.
    res_explain = await client.post(f"/api/quiz-sets/{qs_id}/questions/{qid}/explain")
    assert res_explain.status_code == 200
    with patch("src.quiz.grading_worker.grade_attempt", new=AsyncMock(return_value=fake_grade)):
        processed_explain = await worker._process_next_job()
        assert processed_explain is True

    after_explain = await load_valid_mastery_map(conv_id)
    assert after_explain["module"][mod_id]["attempt_count"] == 1

    # 3. Re-submit correct answer on same question: resets mastery_synced and updates EWMA.
    res_right = await client.post(
        f"/api/quiz-sets/{qs_id}/questions/{qid}/submit",
        json={"user_answer": "A"},
    )
    assert res_right.status_code == 200
    assert res_right.json()["grading_status"] == "graded"

    after_resubmit = await load_valid_mastery_map(conv_id)
    assert after_resubmit["module"][mod_id]["attempt_count"] == 2
    assert after_resubmit["module"][mod_id]["consecutive_wrong"] == 0
    assert after_resubmit["module"][mod_id]["mastery_score"] == pytest.approx(0.45, abs=1e-4)


async def test_chunk_granularity_and_deleted_source_isolation(client: AsyncClient) -> None:
    """Mastery tracks chunks and filters out modules/chunks removed after document deletion."""
    conv_id, mod_id, qs_id, q_ids = await _seed_conversation_and_quiz(
        num_questions=1, chunk_ids=["chunk_a", "chunk_b"]
    )
    res = await client.post(
        f"/api/quiz-sets/{qs_id}/questions/{q_ids[0]}/submit",
        json={"user_answer": "A"},
    )
    assert res.status_code == 200

    mastery = await load_valid_mastery_map(conv_id)
    assert mastery["module"][mod_id]["mastery_score"] == 1.0
    assert mastery["chunk"]["chunk_a"]["mastery_score"] == 1.0
    assert mastery["chunk"]["chunk_b"]["mastery_score"] == 1.0

    # Simulate deleting source document and module removal during replan.
    async with get_connection() as conn:
        await conn.execute("DELETE FROM knowledge_modules WHERE id = ?", (mod_id,))
        await conn.commit()

    filtered = await load_valid_mastery_map(conv_id)
    assert filtered["module"] == {}
    assert filtered["chunk"] == {}


async def test_historical_attempt_backfill(client: AsyncClient) -> None:
    """Existing graded attempts with mastery_synced=0 backfill idempotently on profile read."""
    conv_id, mod_id, _, q_ids = await _seed_conversation_and_quiz(num_questions=2)
    async with get_connection() as conn:
        await conn.execute(
            """
            UPDATE question_attempts
            SET grading_status = 'graded', verdict = 'incorrect', score = 0,
                mastery_synced = 0, graded_at = '2026-12-01T10:00:00+00:00'
            WHERE question_id = ?
            """,
            (q_ids[0],),
        )
        await conn.execute(
            """
            UPDATE question_attempts
            SET grading_status = 'graded', verdict = 'correct', score = 100,
                mastery_synced = 0, graded_at = '2026-12-01T10:05:00+00:00'
            WHERE question_id = ?
            """,
            (q_ids[1],),
        )
        await conn.commit()

    profile = await build_weakness_profile(conv_id)
    assert profile["total_answered"] == 2

    mastery = await load_valid_mastery_map(conv_id)
    assert mastery["module"][mod_id]["attempt_count"] == 2
    assert mastery["module"][mod_id]["mastery_score"] == pytest.approx(0.45, abs=1e-4)

    async with get_connection() as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) AS cnt FROM question_attempts WHERE mastery_synced = 1"
        )
        assert int((await cur.fetchone())["cnt"]) == 2
