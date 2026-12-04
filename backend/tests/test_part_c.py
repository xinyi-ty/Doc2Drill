"""Part C tests for differentiated grading, usage tracking, review, and export."""

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from api.grading_worker import GradingWorker
from api.main import app
from doc2drill.agents.grader import GradingOutput
from doc2drill.config import get_project_config
from doc2drill.database import get_connection, init_db, set_db_path, utc_now_iso
from doc2drill.llm_client import _record_usage


@pytest.fixture()
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide isolated SQLite DB and env config for Part C tests."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    set_db_path(tmp_path / "test_part_c.db")
    await init_db()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _seed_quiz_set(conv_id: str) -> tuple[str, dict[str, str]]:
    """Seed one quiz set with choice, fill_blank, and short_answer questions."""
    qs_id = str(uuid.uuid4())
    now = utc_now_iso()
    q_ids = {
        "choice": str(uuid.uuid4()),
        "fill": str(uuid.uuid4()),
        "short": str(uuid.uuid4()),
    }
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO quiz_sets (id, conversation_id, title, total_count, completed_batches, total_batches, status, created_at) VALUES (?, ?, 'Part C 测验', 3, 1, 1, 'ready', ?)",
            (qs_id, conv_id, now),
        )
        # Choice question
        await conn.execute(
            "INSERT INTO questions (id, quiz_set_id, module_title, question_type, stem, options, correct_answer, answer_hint, sort_order) VALUES (?, ?, '网络层', 'single_choice', 'HTTP 默认端口是？', ?, ?, '80 端口', 0)",
            (
                q_ids["choice"],
                qs_id,
                json.dumps(["A. 21", "B. 80", "C. 443", "D. 8080"]),
                json.dumps("B"),
            ),
        )
        # Fill-blank question
        await conn.execute(
            "INSERT INTO questions (id, quiz_set_id, module_title, question_type, stem, options, correct_answer, answer_hint, sort_order) VALUES (?, ?, '传输层', 'fill_blank', 'TCP 挥手等待 ______。', NULL, ?, '2MSL', 1)",
            (q_ids["fill"], qs_id, json.dumps("2MSL")),
        )
        # Short-answer question with rubric_points
        rubric = [
            {"point": "确保最后ACK到达", "weight": 50},
            {"point": "让旧报文消逝", "weight": 50},
        ]
        await conn.execute(
            "INSERT INTO questions (id, quiz_set_id, module_title, question_type, stem, options, correct_answer, answer_hint, rubric_points, sort_order) VALUES (?, ?, '传输层', 'short_answer', '简述 2MSL 的作用。', NULL, ?, '确保ACK到达并清理旧报文', ?, 2)",
            (
                q_ids["short"],
                qs_id,
                json.dumps("确保ACK到达并清理旧报文"),
                json.dumps(rubric, ensure_ascii=False),
            ),
        )
        for qid in q_ids.values():
            await conn.execute(
                "INSERT INTO question_attempts (id, question_id, quiz_set_id, grading_status) VALUES (?, ?, ?, 'unanswered')",
                (str(uuid.uuid4()), qid, qs_id),
            )
        await conn.commit()
    return qs_id, q_ids


async def test_differentiated_grading_and_review_export(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify local rule grading, incorrect choice auto-explain, rubric grading, review, and MD export."""
    conv_id = (await client.post("/api/conversations", json={"title": "Part C"})).json()["id"]
    qs_id, q_ids = await _seed_quiz_set(conv_id)

    # 1. Exact fill_blank -> 0-cost local match.
    fill_res = await client.post(
        f"/api/quiz-sets/{qs_id}/questions/{q_ids['fill']}/submit",
        json={"user_answer": "  2msl "},
    )
    assert fill_res.status_code == 200
    assert fill_res.json()["grading_status"] == "graded"
    assert fill_res.json()["grading_source"] == "local_rule"
    assert fill_res.json()["verdict"] == "correct"

    # 2. Incorrect choice -> immediate incorrect feedback + auto-queued Agent 3 explanation.
    choice_res = await client.post(
        f"/api/quiz-sets/{qs_id}/questions/{q_ids['choice']}/submit",
        json={"user_answer": "C"},
    )
    assert choice_res.status_code == 200
    assert choice_res.json()["verdict"] == "incorrect"
    assert choice_res.json()["score"] == 0
    assert choice_res.json()["grading_status"] == "queued"

    # 3. Short answer -> queued for Agent 3 rubric evaluation.
    short_res = await client.post(
        f"/api/quiz-sets/{qs_id}/questions/{q_ids['short']}/submit",
        json={"user_answer": "确保最后一次 ACK 能到达对端"},
    )
    assert short_res.status_code == 200
    assert short_res.json()["grading_status"] == "queued"

    worker = GradingWorker()
    with patch(
        "api.grading_worker.grade_attempt",
        side_effect=[
            GradingOutput(
                verdict="incorrect",
                score=0,
                explanation="HTTP 默认端口为 80，443 是 HTTPS 端口。",
            ),
            GradingOutput(
                verdict="partial",
                score=50,
                hit_points=["确保最后ACK到达"],
                missed_points=["让旧报文消逝"],
                explanation="答出了一半要点，遗漏了清理旧报文。",
            ),
        ],
    ):
        assert await worker._process_next_job() is True
        assert await worker._process_next_job() is True

    qs_detail = (await client.get(f"/api/quiz-sets/{qs_id}")).json()
    short_q = [q for q in qs_detail["questions"] if q["id"] == q_ids["short"]][0]
    assert short_q["attempt"]["hit_points"] == ["确保最后ACK到达"]
    assert short_q["attempt"]["missed_points"] == ["让旧报文消逝"]

    # 4. Review endpoint returns wrong & partial questions + module stats.
    rev = (await client.get(f"/api/conversations/{conv_id}/review")).json()
    assert len(rev["wrong_questions"]) == 2
    assert len(rev["module_stats"]) == 2

    # 5. Markdown export (download + local save).
    exp_all = await client.get(f"/api/quiz-sets/{qs_id}/export?scope=all")
    assert exp_all.status_code == 200
    assert "Part C 测验" in exp_all.text

    exp_wrong = await client.get(f"/api/quiz-sets/{qs_id}/export?scope=wrong")
    assert exp_wrong.status_code == 200
    assert "错题集" in exp_wrong.text
    assert "HTTP 默认端口是？" in exp_wrong.text

    monkeypatch.setattr(get_project_config().export, "local_dir", str(tmp_path / "exports"))
    local_res = await client.post(f"/api/quiz-sets/{qs_id}/export-local?scope=wrong")
    assert local_res.status_code == 200
    saved_path = Path(local_res.json()["file_path"])
    assert saved_path.exists()
    assert local_res.json()["question_count"] == 2


async def test_usage_logging_and_cache_hit_stats(client: AsyncClient) -> None:
    """Verify llm_usage_logs recording and /usage aggregation."""
    conv_id = (await client.post("/api/conversations", json={"title": "Usage"})).json()["id"]
    usage_obj = SimpleNamespace(
        prompt_tokens=1000,
        prompt_cache_hit_tokens=800,
        completion_tokens=200,
    )
    await _record_usage(
        role="agent2",
        model="deepseek-flash",
        usage=usage_obj,
        latency_ms=420,
        usage_context={"conversation_id": conv_id, "quiz_set_id": None},
    )

    res = await client.get(f"/api/conversations/{conv_id}/usage")
    assert res.status_code == 200
    data = res.json()
    assert data["total_calls"] == 1
    assert data["input_tokens"] == 1000
    assert data["cached_tokens"] == 800
    assert data["cache_hit_rate"] == 0.8
    assert data["by_role"][0]["agent_role"] == "agent2"
