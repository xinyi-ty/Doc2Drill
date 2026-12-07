"""Cost observability (LLM usage & cache hit rate) and review notebook endpoints."""

import json
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from loguru import logger

from src.core.database import get_connection
from src.core.exceptions import Doc2DrillError, NotFoundError
from src.review.schemas import (
    ModuleAccuracyItem,
    ReviewResponse,
    RoleUsageItem,
    UsageSummaryResponse,
    WeaknessModuleResponse,
    WeaknessProfileResponse,
    WrongQuestionItem,
)
from src.review.weakness import build_weakness_profile, compute_adaptive_allocation

router = APIRouter()


@router.get("/conversations/{conversation_id}/usage", response_model=UsageSummaryResponse)
async def get_conversation_usage(conversation_id: str) -> UsageSummaryResponse:
    """Return aggregated token counts, cached_tokens hit rate, and estimated cost."""
    try:
        async with get_connection() as conn:
            conv = await (
                await conn.execute(
                    "SELECT id FROM conversations WHERE id = ?", (conversation_id,)
                )
            ).fetchone()
            if not conv:
                raise NotFoundError("对话不存在")

            cur = await conn.execute(
                """
                SELECT agent_role,
                       COUNT(*) AS calls,
                       COALESCE(SUM(input_tokens), 0) AS input_tokens,
                       COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                       COALESCE(SUM(output_tokens), 0) AS output_tokens,
                       COALESCE(SUM(estimated_cost), 0.0) AS estimated_cost
                FROM llm_usage_logs
                WHERE conversation_id = ?
                GROUP BY agent_role
                ORDER BY agent_role ASC
                """,
                (conversation_id,),
            )
            rows = [dict(r) for r in await cur.fetchall()]

        by_role = [
            RoleUsageItem(
                agent_role=r["agent_role"],
                calls=int(r["calls"]),
                input_tokens=int(r["input_tokens"]),
                cached_tokens=int(r["cached_tokens"]),
                output_tokens=int(r["output_tokens"]),
                estimated_cost=round(float(r["estimated_cost"]), 6),
            )
            for r in rows
        ]
        total_calls = sum(x.calls for x in by_role)
        total_in = sum(x.input_tokens for x in by_role)
        total_cached = sum(x.cached_tokens for x in by_role)
        total_out = sum(x.output_tokens for x in by_role)
        total_cost = round(sum(x.estimated_cost for x in by_role), 6)
        hit_rate = round((total_cached / total_in), 4) if total_in > 0 else 0.0

        return UsageSummaryResponse(
            conversation_id=conversation_id,
            total_calls=total_calls,
            input_tokens=total_in,
            cached_tokens=total_cached,
            output_tokens=total_out,
            cache_hit_rate=hit_rate,
            estimated_cost=total_cost,
            by_role=by_role,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to fetch usage stats: {exc}")
        raise HTTPException(status_code=500, detail="获取成本统计失败")


@router.get("/conversations/{conversation_id}/review", response_model=ReviewResponse)
async def get_conversation_review(
    conversation_id: str,
    module_title: Optional[str] = Query(None),
    question_type: Optional[str] = Query(None),
) -> ReviewResponse:
    """Return wrong/partial questions and per-module accuracy statistics."""
    try:
        async with get_connection() as conn:
            conv = await (
                await conn.execute(
                    "SELECT id FROM conversations WHERE id = ?", (conversation_id,)
                )
            ).fetchone()
            if not conv:
                raise NotFoundError("对话不存在")

            q_cur = await conn.execute(
                """
                SELECT q.id AS question_id, q.quiz_set_id, qs.title AS quiz_set_title,
                       q.module_id, q.module_title, q.question_type, q.stem, q.options,
                       q.correct_answer, a.user_answer, a.verdict, a.score, a.explanation
                FROM questions q
                JOIN quiz_sets qs ON qs.id = q.quiz_set_id
                JOIN question_attempts a ON a.question_id = q.id
                WHERE qs.conversation_id = ? AND a.verdict IS NOT NULL
                ORDER BY qs.created_at DESC, q.sort_order ASC
                """,
                (conversation_id,),
            )
            answered_rows = [dict(r) for r in await q_cur.fetchall()]

        module_agg: dict[str, dict[str, float]] = {}
        wrong_questions: list[WrongQuestionItem] = []

        for r in answered_rows:
            mod = r["module_title"]
            if mod not in module_agg:
                module_agg[mod] = {"answered": 0, "correct": 0, "score_sum": 0.0}
            module_agg[mod]["answered"] += 1
            if r["verdict"] == "correct":
                module_agg[mod]["correct"] += 1
            module_agg[mod]["score_sum"] += float(r["score"] or 0)

            if r["verdict"] in ("incorrect", "partial"):
                if module_title and r["module_title"] != module_title:
                    continue
                if question_type and r["question_type"] != question_type:
                    continue
                wrong_questions.append(
                    WrongQuestionItem(
                        question_id=r["question_id"],
                        quiz_set_id=r["quiz_set_id"],
                        quiz_set_title=r["quiz_set_title"],
                        module_id=r["module_id"],
                        module_title=r["module_title"],
                        question_type=r["question_type"],
                        stem=r["stem"],
                        options=json.loads(r["options"]) if r["options"] else None,
                        correct_answer=json.loads(r["correct_answer"]),
                        user_answer=json.loads(r["user_answer"])
                        if r["user_answer"] is not None
                        else None,
                        verdict=r["verdict"],
                        score=r["score"],
                        explanation=r["explanation"],
                    )
                )

        module_stats = [
            ModuleAccuracyItem(
                module_title=mod_name,
                answered_count=int(st["answered"]),
                correct_count=int(st["correct"]),
                accuracy=round(st["correct"] / st["answered"], 4)
                if st["answered"] > 0
                else 0.0,
                avg_score=round(st["score_sum"] / st["answered"], 1)
                if st["answered"] > 0
                else 0.0,
            )
            for mod_name, st in module_agg.items()
        ]

        return ReviewResponse(
            conversation_id=conversation_id,
            wrong_questions=wrong_questions,
            module_stats=module_stats,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to fetch review data: {exc}")
        raise HTTPException(status_code=500, detail="获取错题复盘失败")


@router.get(
    "/conversations/{conversation_id}/weakness-profile",
    response_model=WeaknessProfileResponse,
)
async def get_weakness_profile(conversation_id: str) -> WeaknessProfileResponse:
    """Return personal weakness profile and recommended adaptive weights."""
    try:
        async with get_connection() as conn:
            conv = await (
                await conn.execute(
                    "SELECT id FROM conversations WHERE id = ?", (conversation_id,)
                )
            ).fetchone()
            if not conv:
                raise NotFoundError("对话不存在")

        profile = await build_weakness_profile(conversation_id)
        quota = await compute_adaptive_allocation(conversation_id, 10)
        share_by_mod = {
            str(item["module_id"]): round(int(item["count"]) / 10.0, 2)
            for item in quota["module_allocations"]
        }
        enriched_modules = []
        for m in profile["modules"]:
            mid = str(m.get("module_id") or "")
            enriched_modules.append(
                WeaknessModuleResponse(
                    **m,
                    recommended_share=share_by_mod.get(mid, 0.0),
                )
            )
        return WeaknessProfileResponse(
            conversation_id=conversation_id,
            total_answered=profile["total_answered"],
            recommended_buckets=quota["bucket_summary"] if quota["is_effective"] else {},
            modules=enriched_modules,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to build weakness profile: {exc}")
        raise HTTPException(status_code=500, detail="获取薄弱点画像失败")
