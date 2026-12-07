"""Stage 4 regression tests for adaptive config validation, extreme buckets, dedup, and deletion."""

import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from src.core.config import AdaptiveRecommendationConfig, get_project_config
from src.core.database import get_connection, init_db, set_db_path, utc_now_iso
from src.main import app
from src.planning.agent import ModuleAllocation, QuizDispatchPlan
from src.quiz.generator import GeneratedQuestion
from src.quiz.service import _execute_pending_batches, create_batches_for_plan
from src.review.weakness import apply_mastery_update, compute_adaptive_allocation


@pytest.fixture()
async def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide isolated SQLite DB for Stage 4 regression tests."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    set_db_path(tmp_path / "test_stage4.db")
    await init_db()


async def _seed_modules(conv_id: str, count: int) -> list[str]:
    mod_ids = [str(uuid.uuid4()) for _ in range(count)]
    now = utc_now_iso()
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "Stage 4 Conv", now, now),
        )
        await conn.execute(
            """
            INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at)
            VALUES (?, ?, 'doc.md', 'study_material', '测试正文内容', 6, ?)
            """,
            (str(uuid.uuid4()), conv_id, now),
        )
        for idx, mid in enumerate(mod_ids):
            await conn.execute(
                """
                INSERT INTO knowledge_modules (
                    id, conversation_id, title, summary, source_doc_ids,
                    source_chunk_ids, sort_order, created_at
                )
                VALUES (?, ?, ?, ?, '[]', ?, ?, ?)
                """,
                (mid, conv_id, f"模块{idx + 1}", f"摘要{idx + 1}", json.dumps([f"c_{idx}"]), idx, now),
            )
        await conn.commit()
    return mod_ids


async def _seed_attempt(
    conv_id: str,
    mod_id: str,
    *,
    verdict: str,
    score: int,
    tested_at: str,
    chunk_ids: list[str] | None = None,
) -> None:
    qs_id, q_id, att_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO quiz_sets (id, conversation_id, title, total_count, status, created_at) VALUES (?, ?, 'QS', 1, 'ready', ?)",
            (qs_id, conv_id, tested_at),
        )
        await conn.execute(
            """
            INSERT INTO questions (
                id, quiz_set_id, module_id, module_title, question_type,
                stem, correct_answer, answer_hint, source_chunk_ids, sort_order
            )
            VALUES (?, ?, ?, '模块', 'single_choice', '题干', '"A"', '提示', ?, 0)
            """,
            (q_id, qs_id, mod_id, json.dumps(chunk_ids or [])),
        )
        await conn.execute(
            """
            INSERT INTO question_attempts (
                id, question_id, quiz_set_id, grading_status, verdict, score, submitted_at, graded_at
            )
            VALUES (?, ?, ?, 'graded', ?, ?, ?, ?)
            """,
            (att_id, q_id, qs_id, verdict, score, tested_at, tested_at),
        )
        await apply_mastery_update(
            conn,
            conversation_id=conv_id,
            attempt_id=att_id,
            module_id=mod_id,
            source_chunk_ids=chunk_ids or [],
            verdict=verdict,
            score=score,
            tested_at=tested_at,
        )
        await conn.commit()


async def test_adaptive_config_validation_and_non_normalized_ratios(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validate config boundaries and ratio normalization under non-1.0 sum configs."""
    with pytest.raises(ValidationError):
        AdaptiveRecommendationConfig(weak_threshold=0.85, mastered_threshold=0.80)
    with pytest.raises(ValidationError):
        AdaptiveRecommendationConfig(exploit_ratio=0.0, explore_ratio=0.0, review_ratio=0.0)

    conv_id = str(uuid.uuid4())
    m_weak, m_untested, m_mastered = await _seed_modules(conv_id, 3)
    await _seed_attempt(conv_id, m_weak, verdict="incorrect", score=0, tested_at="2026-12-07T01:00:00+00:00")
    await _seed_attempt(conv_id, m_mastered, verdict="correct", score=100, tested_at="2026-12-07T01:00:00+00:00")
    await _seed_attempt(conv_id, m_mastered, verdict="correct", score=100, tested_at="2026-12-07T02:00:00+00:00")

    cfg = get_project_config().adaptive_recommendation
    monkeypatch.setattr(cfg, "exploit_ratio", 0.7)
    monkeypatch.setattr(cfg, "explore_ratio", 0.2)
    monkeypatch.setattr(cfg, "review_ratio", 0.2)

    plan = await compute_adaptive_allocation(conv_id, 11)
    assert plan["bucket_summary"] == {"exploit": 7, "explore": 2, "review": 2}
    assert sum(m["count"] for m in plan["module_allocations"]) == 11


async def test_extreme_bucket_distributions_and_tiny_totals(isolated_db) -> None:
    """Verify all-weak fallback, all-mastered recency ordering, and tiny total_count=1/2."""
    # 1. All weak modules -> 100% fallback to exploit
    conv_weak = str(uuid.uuid4())
    w1, w2 = await _seed_modules(conv_weak, 2)
    await _seed_attempt(conv_weak, w1, verdict="incorrect", score=0, tested_at="2026-12-07T01:00:00+00:00")
    await _seed_attempt(conv_weak, w2, verdict="partial", score=50, tested_at="2026-12-07T01:00:00+00:00")

    plan_weak = await compute_adaptive_allocation(conv_weak, 6)
    assert plan_weak["bucket_summary"] == {"exploit": 6, "explore": 0, "review": 0}
    assert sum(m["count"] for m in plan_weak["module_allocations"]) == 6

    tiny_one = await compute_adaptive_allocation(conv_weak, 1)
    assert sum(m["count"] for m in tiny_one["module_allocations"]) == 1

    # 2. All mastered modules -> 100% fallback to review, older module prioritized
    conv_mast = str(uuid.uuid4())
    m_old, m_recent = await _seed_modules(conv_mast, 2)
    await _seed_attempt(conv_mast, m_old, verdict="correct", score=100, tested_at="2026-11-20T01:00:00+00:00")
    await _seed_attempt(conv_mast, m_old, verdict="correct", score=100, tested_at="2026-11-21T01:00:00+00:00")
    await _seed_attempt(conv_mast, m_recent, verdict="correct", score=100, tested_at="2026-12-07T01:00:00+00:00")
    await _seed_attempt(conv_mast, m_recent, verdict="correct", score=100, tested_at="2026-12-07T02:00:00+00:00")

    plan_mast = await compute_adaptive_allocation(conv_mast, 5)
    assert plan_mast["bucket_summary"] == {"exploit": 0, "explore": 0, "review": 5}
    counts = {m["module_id"]: m["count"] for m in plan_mast["module_allocations"]}
    assert counts[m_old] > counts[m_recent]


async def test_two_round_adaptive_dedup_and_doc_delete_isolation(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify multi-round stem dedup pool works in adaptive mode and deleted modules disappear."""
    monkeypatch.setattr(get_project_config().quiz_generation, "enable_reviewer", False)
    conv_id = str(uuid.uuid4())
    mod_ids = await _seed_modules(conv_id, 2)
    await _seed_attempt(
        conv_id, mod_ids[0], verdict="incorrect", score=0, tested_at="2026-12-07T01:00:00+00:00", chunk_ids=["c_0"]
    )

    qs_id = str(uuid.uuid4())
    async with get_connection() as conn:
        await conn.execute(
            """
            INSERT INTO quiz_sets (id, conversation_id, title, total_count, is_adaptive, status, created_at)
            VALUES (?, ?, 'Adaptive2', 1, 1, 'generating', ?)
            """,
            (qs_id, conv_id, utc_now_iso()),
        )
        await conn.commit()

    plan = QuizDispatchPlan(
        title="Adaptive2",
        adaptive_mode=True,
        allocations=[ModuleAllocation(module_id=mod_ids[0], module_title="模块1", single_choice=1)],
    )
    await create_batches_for_plan(qs_id, plan)

    captured_prompts: list[str] = []

    async def _fake_gen(system_prompt, user_prompt, *args, **kwargs):
        captured_prompts.append(user_prompt)
        return type(
            "Out",
            (),
            {
                "questions": [
                    GeneratedQuestion(
                        question_type="single_choice",
                        stem="第二轮自适应新题",
                        options=["A", "B"],
                        correct_answer="A",
                        answer_hint="提示",
                        source_chunk_ids=["C1"],
                    )
                ]
            },
        )()

    with patch("src.quiz.generator.call_llm_structured", side_effect=_fake_gen):
        await _execute_pending_batches(qs_id, conv_id)

    assert len(captured_prompts) == 1
    assert "题干" in captured_prompts[0]  # Previous stem loaded into dedup pool

    # Delete mod_ids[0] and verify adaptive allocation + endpoint exclude it cleanly
    async with get_connection() as conn:
        await conn.execute("DELETE FROM knowledge_modules WHERE id = ?", (mod_ids[0],))
        await conn.commit()

    after_del = await compute_adaptive_allocation(conv_id, 4)
    assert all(m["module_id"] != mod_ids[0] for m in after_del["module_allocations"])

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get(f"/api/conversations/{conv_id}/weakness-profile")
        assert res.status_code == 200
        assert all(m["module_id"] != mod_ids[0] for m in res.json()["modules"])
