"""Personal weakness profile aggregation for adaptive reinforcement quizzing."""

import json
from collections import Counter
from typing import Any, Optional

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


def _parse_str_list(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if str(item).strip()]


async def build_module_weakness_context(
    conversation_id: str,
) -> dict[str, dict[str, Any]]:
    """Aggregate per-module wrong chunks, missed points, and recent wrong items for Agent 2."""
    async with get_connection() as conn:
        mod_cur = await conn.execute(
            "SELECT id, title, source_chunk_ids FROM knowledge_modules WHERE conversation_id = ?",
            (conversation_id,),
        )
        modules = [dict(r) for r in await mod_cur.fetchall()]

        wrong_cur = await conn.execute(
            """
            SELECT q.module_id, q.module_title, q.question_type, q.stem, q.answer_hint,
                   q.source_chunk_ids, a.verdict, a.missed_points
            FROM questions q
            JOIN quiz_sets qs ON qs.id = q.quiz_set_id
            JOIN question_attempts a ON a.question_id = q.id
            WHERE qs.conversation_id = ? AND a.verdict IN ('incorrect', 'partial')
            ORDER BY COALESCE(a.graded_at, a.submitted_at) DESC
            """,
            (conversation_id,),
        )
        wrong_rows = [dict(r) for r in await wrong_cur.fetchall()]

    if not modules or not wrong_rows:
        return {}

    valid_mod_ids = {str(m["id"]) for m in modules}
    title_to_mod_id = {str(m["title"]): str(m["id"]) for m in modules}
    mod_chunk_sets = {
        str(m["id"]): set(_parse_str_list(m.get("source_chunk_ids"))) for m in modules
    }

    per_mod: dict[str, dict[str, Any]] = {}
    for r in wrong_rows:
        q_cids = _parse_str_list(r.get("source_chunk_ids"))
        raw_mid = str(r.get("module_id") or "")
        target_mid: Optional[str] = None
        if raw_mid in valid_mod_ids:
            target_mid = raw_mid
        elif q_cids:
            q_set = set(q_cids)
            best_mid = ""
            best_overlap = 0
            for mid, cset in mod_chunk_sets.items():
                overlap = len(q_set & cset)
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_mid = mid
            if best_mid:
                target_mid = best_mid
        if target_mid is None:
            target_mid = title_to_mod_id.get(str(r.get("module_title") or ""))
        if not target_mid:
            continue

        bucket = per_mod.setdefault(
            target_mid,
            {
                "weak_chunk_counts": Counter(),
                "missed_counter": Counter(),
                "recent_wrong_items": [],
            },
        )
        valid_q_cids = [cid for cid in q_cids if cid in mod_chunk_sets.get(target_mid, set())]
        for cid in valid_q_cids or q_cids:
            bucket["weak_chunk_counts"][cid] += 1

        missed = _parse_str_list(r.get("missed_points"))
        if missed:
            for pt in missed:
                bucket["missed_counter"][pt] += 1
        elif r.get("answer_hint"):
            bucket["missed_counter"][str(r["answer_hint"])[:60]] += 1

        if len(bucket["recent_wrong_items"]) < 4:
            bucket["recent_wrong_items"].append(
                {
                    "question_type": str(r.get("question_type") or ""),
                    "stem": str(r.get("stem") or "").strip()[:80],
                    "verdict": str(r.get("verdict") or ""),
                    "missed_points": missed or (
                        [str(r["answer_hint"])[:60]] if r.get("answer_hint") else []
                    ),
                    "source_chunk_ids": valid_q_cids or q_cids,
                }
            )

    result: dict[str, dict[str, Any]] = {}
    for mid, bucket in per_mod.items():
        result[mid] = {
            "weak_chunk_counts": dict(bucket["weak_chunk_counts"]),
            "top_missed_points": [pt for pt, _ in bucket["missed_counter"].most_common(5)],
            "recent_wrong_items": bucket["recent_wrong_items"],
        }
    return result


def format_module_weakness_for_generator(
    module_ctx: Optional[dict[str, Any]],
    chunk_id_to_label: dict[str, str],
) -> str:
    """Format module wrong-question context with [Ck] labels for Agent 2 user_prompt."""
    if not module_ctx:
        return ""
    lines: list[str] = []
    top_missed = module_ctx.get("top_missed_points") or []
    if top_missed:
        lines.append(f"- 高频遗漏/失分考点：{'、'.join(top_missed)}")

    weak_counts: dict[str, int] = module_ctx.get("weak_chunk_counts") or {}
    labeled_counts = [
        f"[{chunk_id_to_label[cid]}](出错{cnt}次)"
        for cid, cnt in sorted(weak_counts.items(), key=lambda kv: -kv[1])
        if cid in chunk_id_to_label
    ]
    if labeled_counts:
        lines.append(f"- 高频出错切片：{', '.join(labeled_counts[:5])}")

    recent_items = module_ctx.get("recent_wrong_items") or []
    if recent_items:
        lines.append("- 近期错题参考（仅提取薄弱考点，务必更换场景/角度出变式题，严禁照抄）：")
        for item in recent_items:
            labels = [
                f"[{chunk_id_to_label[cid]}]"
                for cid in (item.get("source_chunk_ids") or [])
                if cid in chunk_id_to_label
            ]
            label_tag = f" 切片:{','.join(labels)}" if labels else ""
            missed_str = "；".join(item.get("missed_points") or []) or "概念混淆"
            lines.append(
                f"  * [{item['question_type']}/{item['verdict']}{label_tag}] "
                f"{item['stem']}｜薄弱点：{missed_str}"
            )
    return "\n".join(lines)
