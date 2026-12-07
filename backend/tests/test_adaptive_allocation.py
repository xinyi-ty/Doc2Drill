"""Stage 2 tests for 60/25/15 adaptive quota allocator, chunk rotation, and tool rebalancing."""

import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from src.chat.tools import (
    ChatToolContext,
    DispatchQuizArgs,
    _handle_dispatch_quiz,
)
from src.core.database import get_connection, init_db, set_db_path, utc_now_iso
from src.main import app
from src.planning.agent import ModuleAllocation
from src.quiz.generator import GeneratedQuestion, generate_module_questions
from src.quiz.service import _assign_target_chunks_for_batch
from src.review.weakness import (
    apply_mastery_update,
    compute_adaptive_allocation,
    format_module_weakness_for_generator,
)


@pytest.fixture()
async def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide isolated SQLite DB for Stage 2 allocation tests."""
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    set_db_path(tmp_path / "test_stage2.db")
    await init_db()


async def _seed_three_modules(conv_id: str) -> list[str]:
    mod_ids = [str(uuid.uuid4()) for _ in range(3)]
    now = utc_now_iso()
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "Stage 2 Conv", now, now),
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
                (
                    mid,
                    conv_id,
                    f"模块{idx + 1}",
                    f"摘要{idx + 1}",
                    json.dumps([f"c_{idx}_a", f"c_{idx}_b"]),
                    idx,
                    now,
                ),
            )
        await conn.commit()
    return mod_ids


async def _record_attempt(
    conv_id: str,
    mod_id: str,
    *,
    verdict: str,
    score: int,
    tested_at: str,
    chunk_ids: list[str] | None = None,
) -> None:
    qs_id = str(uuid.uuid4())
    q_id = str(uuid.uuid4())
    att_id = str(uuid.uuid4())
    async with get_connection() as conn:
        await conn.execute(
            """
            INSERT INTO quiz_sets (id, conversation_id, title, total_count, status, created_at)
            VALUES (?, ?, 'QS', 1, 'ready', ?)
            """,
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


async def test_three_bucket_allocation_and_ewma_annealing(isolated_db) -> None:
    """Verify 60/25/15 bucket quotas and quota reduction after EWMA annealing."""
    conv_id = str(uuid.uuid4())
    mod_weak, mod_untested, mod_mastered = await _seed_three_modules(conv_id)

    # Cold start -> uniform explore
    cold = await compute_adaptive_allocation(conv_id, 9)
    assert cold["is_effective"] is False
    assert cold["bucket_summary"] == {"exploit": 0, "explore": 9, "review": 0}
    assert sum(m["count"] for m in cold["module_allocations"]) == 9

    # Seed weak (2 wrong) and mastered (2 right)
    await _record_attempt(
        conv_id, mod_weak, verdict="incorrect", score=0, tested_at="2026-12-07T01:00:00+00:00"
    )
    await _record_attempt(
        conv_id, mod_weak, verdict="incorrect", score=0, tested_at="2026-12-07T02:00:00+00:00"
    )
    await _record_attempt(
        conv_id, mod_mastered, verdict="correct", score=100, tested_at="2026-12-07T01:00:00+00:00"
    )
    await _record_attempt(
        conv_id, mod_mastered, verdict="correct", score=100, tested_at="2026-12-07T02:00:00+00:00"
    )

    plan = await compute_adaptive_allocation(conv_id, 10)
    assert plan["is_effective"] is True
    assert plan["bucket_summary"] == {"exploit": 6, "explore": 3, "review": 1}
    counts_by_mod = {m["module_id"]: m["count"] for m in plan["module_allocations"]}
    assert counts_by_mod[mod_weak] == 6
    assert counts_by_mod[mod_untested] == 3
    assert counts_by_mod[mod_mastered] == 1

    # Anneal mod_weak with 4 consecutive correct answers -> mastery crosses 0.80
    for idx in range(4):
        await _record_attempt(
            conv_id,
            mod_weak,
            verdict="correct",
            score=100,
            tested_at=f"2026-12-07T03:0{idx}:00+00:00",
        )

    annealed = await compute_adaptive_allocation(conv_id, 10)
    assert annealed["bucket_summary"]["exploit"] == 0
    assert sum(m["count"] for m in annealed["module_allocations"]) == 10
    weak_entry = next(
        m for m in annealed["module_allocations"] if m["module_id"] == mod_weak
    )
    assert weak_entry["bucket"] == "review"
    assert weak_entry["count"] < 6


async def test_dispatch_quiz_rebalance_and_explicit_scope(isolated_db) -> None:
    """Verify tool rebalancing preserves question types and respects explicit single-module scope."""
    conv_id = str(uuid.uuid4())
    mod_weak, mod_untested, mod_mastered = await _seed_three_modules(conv_id)
    await _record_attempt(
        conv_id, mod_weak, verdict="incorrect", score=0, tested_at="2026-12-07T01:00:00+00:00"
    )
    await _record_attempt(
        conv_id, mod_mastered, verdict="correct", score=100, tested_at="2026-12-07T01:00:00+00:00"
    )
    await _record_attempt(
        conv_id, mod_mastered, verdict="correct", score=100, tested_at="2026-12-07T02:00:00+00:00"
    )

    # Full-scope adaptive rebalance (10 questions: 4 single, 2 multiple, 2 fill, 2 short)
    ctx_full = ChatToolContext(conversation_id=conv_id, planning_status="ready")
    args_full = DispatchQuizArgs(
        title="全模块巩固",
        adaptive_mode=True,
        use_recommended_quota=True,
        allocations=[
            ModuleAllocation(
                module_id=mod_weak,
                module_title="模块1",
                single_choice=1,
                multiple_choice=1,
                fill_blank=1,
                short_answer=0,
            ),
            ModuleAllocation(
                module_id=mod_untested,
                module_title="模块2",
                single_choice=2,
                multiple_choice=0,
                fill_blank=1,
                short_answer=1,
            ),
            ModuleAllocation(
                module_id=mod_mastered,
                module_title="模块3",
                single_choice=1,
                multiple_choice=1,
                fill_blank=0,
                short_answer=1,
            ),
        ],
    )
    with patch("src.chat.tools.spawn_quiz_execution"):
        res_full = await _handle_dispatch_quiz(args_full, ctx_full)

    assert res_full["ok"] is True
    assert res_full["total_count"] == 10
    assert res_full["recommendation_summary"]["bucket_summary"] == {
        "exploit": 6,
        "explore": 3,
        "review": 1,
    }

    async with get_connection() as conn:
        b_cur = await conn.execute(
            """
            SELECT module_id,
                   SUM(single_choice_count) AS sc,
                   SUM(multiple_choice_count) AS mc,
                   SUM(fill_blank_count) AS fb,
                   SUM(short_answer_count) AS sa
            FROM quiz_batches
            WHERE quiz_set_id = ?
            GROUP BY module_id
            """,
            (res_full["quiz_set_id"],),
        )
        rows = {str(r["module_id"]): dict(r) for r in await b_cur.fetchall()}

    assert sum(r["sc"] for r in rows.values()) == 4
    assert sum(r["mc"] for r in rows.values()) == 2
    assert sum(r["fb"] for r in rows.values()) == 2
    assert sum(r["sa"] for r in rows.values()) == 2
    assert sum(rows[mod_weak][k] for k in ("sc", "mc", "fb", "sa")) == 6

    # Explicit single-module request must NOT expand to other modules
    ctx_single = ChatToolContext(conversation_id=conv_id, planning_status="ready")
    args_single = DispatchQuizArgs(
        title="单模块练习",
        adaptive_mode=True,
        use_recommended_quota=True,
        allocations=[
            ModuleAllocation(
                module_id=mod_weak,
                module_title="模块1",
                single_choice=4,
            )
        ],
    )
    with patch("src.chat.tools.spawn_quiz_execution"):
        res_single = await _handle_dispatch_quiz(args_single, ctx_single)
    assert res_single["ok"] is True
    async with get_connection() as conn:
        m_cur = await conn.execute(
            "SELECT DISTINCT module_id FROM quiz_batches WHERE quiz_set_id = ?",
            (res_single["quiz_set_id"],),
        )
        distinct_mods = [str(r["module_id"]) for r in await m_cur.fetchall()]
    assert distinct_mods == [mod_weak]


async def test_chunk_rotation_and_prompt_prefix_invariance(isolated_db) -> None:
    """Verify multi-batch weak chunk rotation and unchanged generator system_prompt prefix."""
    mod_chunks = [
        {"id": "c1", "heading_path": "H1", "chunk_summary": "S1"},
        {"id": "c2", "heading_path": "H2", "chunk_summary": "S2"},
        {"id": "c3", "heading_path": "H3", "chunk_summary": "S3"},
        {"id": "c4", "heading_path": "H4", "chunk_summary": "S4"},
    ]
    c_map = {f"c{i}": f"C{i}" for i in range(1, 5)}
    priorities = {"c1": 0.95, "c2": 0.85, "c3": 0.15}
    mastery_scores = {"c1": 0.1, "c2": 0.2, "c3": 0.95}

    b0 = _assign_target_chunks_for_batch(
        mod_chunks,
        c_map,
        batch_rank=0,
        total_module_batches=2,
        chunk_priorities=priorities,
        chunk_mastery_scores=mastery_scores,
        is_adaptive=True,
    )
    b1 = _assign_target_chunks_for_batch(
        mod_chunks,
        c_map,
        batch_rank=1,
        total_module_batches=2,
        chunk_priorities=priorities,
        chunk_mastery_scores=mastery_scores,
        is_adaptive=True,
    )
    assert b0[0].startswith("[C1]")
    assert b1[0].startswith("[C2]")
    assert "掌握度 10%" in b0[0]

    # Verify consecutive_wrong hint enters user_prompt only, keeping system_prompt identical
    weakness_text = format_module_weakness_for_generator(
        {
            "consecutive_wrong": 3,
            "top_missed_points": ["慢启动阈值"],
            "weak_chunk_counts": {"c1": 3},
            "recent_wrong_items": [],
        },
        c_map,
    )
    assert "连续答错 3 次" in weakness_text

    captured: list[tuple[str, str]] = []

    async def _fake_structured(system_prompt, user_prompt, *args, **kwargs):
        captured.append((system_prompt, user_prompt))
        return type(
            "Out",
            (),
            {
                "questions": [
                    GeneratedQuestion(
                        question_type="single_choice",
                        stem="Q",
                        options=["A", "B"],
                        correct_answer="A",
                        answer_hint="H",
                        source_chunk_ids=["C1"],
                    )
                ]
            },
        )()

    alloc = ModuleAllocation(module_id="m1", module_title="M1", single_choice=1)
    with patch("src.quiz.generator.call_llm_structured", side_effect=_fake_structured):
        await generate_module_questions(
            module_title="M1",
            module_summary="Sum",
            module_text="[C1] text",
            allocation=alloc,
            weakness_context="",
            target_chunk_hints=None,
        )
        await generate_module_questions(
            module_title="M1",
            module_summary="Sum",
            module_text="[C1] text",
            allocation=alloc,
            weakness_context=weakness_text,
            target_chunk_hints=b0,
        )

    assert captured[0][0] == captured[1][0]
    assert "连续答错 3 次" not in captured[0][1]
    assert "连续答错 3 次" in captured[1][1]


async def test_stage3_weakness_profile_and_recommendation_note_endpoints(isolated_db) -> None:
    """Verify weakness-profile exposes buckets/shares and quiz endpoints persist recommendation_note."""
    conv_id = str(uuid.uuid4())
    mod_weak, mod_untested, mod_mastered = await _seed_three_modules(conv_id)
    await _record_attempt(
        conv_id, mod_weak, verdict="incorrect", score=0, tested_at="2026-12-07T01:00:00+00:00"
    )
    await _record_attempt(
        conv_id, mod_weak, verdict="incorrect", score=0, tested_at="2026-12-07T02:00:00+00:00"
    )
    await _record_attempt(
        conv_id, mod_mastered, verdict="correct", score=100, tested_at="2026-12-07T01:00:00+00:00"
    )
    await _record_attempt(
        conv_id, mod_mastered, verdict="correct", score=100, tested_at="2026-12-07T02:00:00+00:00"
    )

    ctx = ChatToolContext(conversation_id=conv_id, planning_status="ready")
    args = DispatchQuizArgs(
        title="推荐巩固测试",
        adaptive_mode=True,
        use_recommended_quota=True,
        allocations=[
            ModuleAllocation(module_id=mod_weak, module_title="模块1", single_choice=4),
            ModuleAllocation(module_id=mod_untested, module_title="模块2", single_choice=3),
            ModuleAllocation(module_id=mod_mastered, module_title="模块3", single_choice=3),
        ],
    )
    with patch("src.chat.tools.spawn_quiz_execution"):
        dispatched = await _handle_dispatch_quiz(args, ctx)

    assert ctx.created_quiz_set is not None
    assert "自适应配比（10题）" in ctx.created_quiz_set.recommendation_note
    qs_id = dispatched["quiz_set_id"]

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        prof_res = await client.get(f"/api/conversations/{conv_id}/weakness-profile")
        assert prof_res.status_code == 200
        prof_body = prof_res.json()
        assert prof_body["recommended_buckets"] == {"exploit": 6, "explore": 3, "review": 1}
        mods_by_id = {m["module_id"]: m for m in prof_body["modules"]}
        assert mods_by_id[mod_weak]["mastery_score"] == 0.0
        assert mods_by_id[mod_weak]["consecutive_wrong"] == 2
        assert mods_by_id[mod_weak]["recommended_share"] == 0.6

        detail_res = await client.get(f"/api/conversations/{conv_id}/detail")
        assert detail_res.status_code == 200
        qs_list = {q["id"]: q for q in detail_res.json()["quiz_sets"]}
        assert "薄弱强化 6 题" in qs_list[qs_id]["recommendation_note"]

        qs_res = await client.get(f"/api/quiz-sets/{qs_id}")
        assert qs_res.status_code == 200
        assert "薄弱强化 6 题" in qs_res.json()["quiz_set"]["recommendation_note"]


async def test_weakness_toggle_off_keeps_normal_ratio_and_preserves_mastery(
    isolated_db,
) -> None:
    """When use_weakness_recommendation=False, dispatch keeps normal proportions without erasing mastery."""
    conv_id = str(uuid.uuid4())
    mod_weak, mod_untested, mod_mastered = await _seed_three_modules(conv_id)
    await _record_attempt(
        conv_id, mod_weak, verdict="incorrect", score=0, tested_at="2026-12-07T01:00:00+00:00"
    )
    await _record_attempt(
        conv_id, mod_mastered, verdict="correct", score=100, tested_at="2026-12-07T01:00:00+00:00"
    )

    ctx_off = ChatToolContext(
        conversation_id=conv_id,
        planning_status="ready",
        use_weakness_recommendation=False,
    )
    args = DispatchQuizArgs(
        title="均衡出题",
        adaptive_mode=True,
        use_recommended_quota=True,
        allocations=[
            ModuleAllocation(module_id=mod_weak, module_title="模块1", single_choice=2),
            ModuleAllocation(module_id=mod_untested, module_title="模块2", single_choice=2),
            ModuleAllocation(module_id=mod_mastered, module_title="模块3", single_choice=2),
        ],
    )
    with patch("src.chat.tools.spawn_quiz_execution"):
        res = await _handle_dispatch_quiz(args, ctx_off)

    assert res["ok"] is True
    assert res["adaptive_mode"] is False
    assert "recommendation_summary" not in res
    assert ctx_off.created_quiz_set is not None
    assert ctx_off.created_quiz_set.recommendation_note == ""

    async with get_connection() as conn:
        b_cur = await conn.execute(
            "SELECT module_id, SUM(single_choice_count) AS cnt FROM quiz_batches WHERE quiz_set_id = ? GROUP BY module_id",
            (res["quiz_set_id"],),
        )
        counts = {str(r["module_id"]): int(r["cnt"]) for r in await b_cur.fetchall()}
    assert counts == {mod_weak: 2, mod_untested: 2, mod_mastered: 2}

    # Existing mastery weights remain intact
    plan = await compute_adaptive_allocation(conv_id, 10)
    assert plan["is_effective"] is True
