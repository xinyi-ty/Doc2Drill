"""Personal weakness profile aggregation for adaptive reinforcement quizzing."""

import json
from collections import Counter
from typing import Any

from doc2drill.database import get_connection


async def build_weakness_profile(conversation_id: str) -> dict[str, Any]:
    """Aggregate per-module mastery, missed rubric points, and recommended quiz weights."""
    async with get_connection() as conn:
        mod_cur = await conn.execute(
            "SELECT id, title, summary FROM knowledge_modules WHERE conversation_id = ? ORDER BY sort_order ASC",
            (conversation_id,),
        )
        modules = [dict(r) for r in await mod_cur.fetchall()]

        att_cur = await conn.execute(
            """
            SELECT q.module_id, q.module_title, q.question_type, q.answer_hint,
                   a.verdict, a.score, a.missed_points
            FROM questions q
            JOIN quiz_sets qs ON qs.id = q.quiz_set_id
            JOIN question_attempts a ON a.question_id = q.id
            WHERE qs.conversation_id = ? AND a.verdict IS NOT NULL
            """,
            (conversation_id,),
        )
        rows = [dict(r) for r in await att_cur.fetchall()]

    agg: dict[str, dict[str, Any]] = {}
    for m in modules:
        agg[m["title"]] = {
            "module_id": m["id"],
            "module_title": m["title"],
            "answered_count": 0,
            "correct_count": 0,
            "score_sum": 0.0,
            "missed_counter": Counter(),
        }

    for r in rows:
        title = r["module_title"]
        if title not in agg:
            agg[title] = {
                "module_id": r["module_id"],
                "module_title": title,
                "answered_count": 0,
                "correct_count": 0,
                "score_sum": 0.0,
                "missed_counter": Counter(),
            }
        entry = agg[title]
        entry["answered_count"] += 1
        if r["verdict"] == "correct":
            entry["correct_count"] += 1
        entry["score_sum"] += float(r["score"] or 0)

        if r["verdict"] in ("incorrect", "partial"):
            missed = json.loads(r["missed_points"]) if r.get("missed_points") else []
            if missed:
                for pt in missed:
                    entry["missed_counter"][str(pt)] += 1
            elif r.get("answer_hint"):
                entry["missed_counter"][str(r["answer_hint"])[:60]] += 1

    module_profiles: list[dict[str, Any]] = []
    for entry in agg.values():
        answered = entry["answered_count"]
        correct = entry["correct_count"]
        accuracy = round(correct / answered, 4) if answered > 0 else 0.0
        avg_score = round(entry["score_sum"] / answered, 1) if answered > 0 else 0.0

        if answered == 0:
            weight = 1.0
            level = "untested"
        elif accuracy < 0.6:
            weight = 1.6
            level = "weak"
        elif accuracy < 0.85 or answered < 3:
            weight = 1.0
            level = "moderate"
        else:
            weight = 0.6
            level = "mastered"

        top_missed = [pt for pt, _ in entry["missed_counter"].most_common(4)]
        module_profiles.append(
            {
                "module_id": entry["module_id"],
                "module_title": entry["module_title"],
                "answered_count": answered,
                "correct_count": correct,
                "accuracy": accuracy,
                "avg_score": avg_score,
                "mastery_level": level,
                "recommended_weight": weight,
                "top_missed_points": top_missed,
            }
        )

    module_profiles.sort(key=lambda item: (-item["recommended_weight"], item["accuracy"]))
    return {
        "conversation_id": conversation_id,
        "total_answered": sum(m["answered_count"] for m in module_profiles),
        "modules": module_profiles,
    }


def format_weakness_summary(profile: dict[str, Any]) -> str:
    """Format weakness profile into a concise prompt block for Agent 1."""
    if profile["total_answered"] == 0:
        return "（尚无历史作答记录，按常规均衡分配）"
    lines: list[str] = []
    for m in profile["modules"]:
        missed = "、".join(m["top_missed_points"]) or "无"
        lines.append(
            f"- {m['module_title']}（ID: {m['module_id']}）：已答 {m['answered_count']} 题，"
            f"正确率 {int(m['accuracy'] * 100)}%，状态={m['mastery_level']}，"
            f"建议权重={m['recommended_weight']}，高频薄弱点：{missed}"
        )
    return "\n".join(lines)
