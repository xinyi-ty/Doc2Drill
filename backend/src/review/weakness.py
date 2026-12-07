"""Personal weakness profile aggregation for adaptive reinforcement quizzing."""

import json
import uuid
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Optional

import aiosqlite

from src.core.config import get_project_config
from src.core.database import get_connection


def compute_priority_score(
    mastery_score: float,
    last_tested_at: Optional[str],
    *,
    now: Optional[datetime] = None,
    beta: Optional[float] = None,
    half_life_days: Optional[float] = None,
) -> float:
    """Combine inverse EWMA mastery with a bounded recency decay term."""
    cfg = get_project_config().adaptive_recommendation
    eff_beta = cfg.decay_beta if beta is None else beta
    eff_half_life = cfg.decay_half_life_days if half_life_days is None else half_life_days
    clamped = max(0.0, min(1.0, float(mastery_score)))
    days_elapsed = 0.0
    if last_tested_at:
        try:
            tested_dt = datetime.fromisoformat(str(last_tested_at))
            if tested_dt.tzinfo is None:
                tested_dt = tested_dt.replace(tzinfo=timezone.utc)
            ref_now = now or datetime.now(timezone.utc)
            if ref_now.tzinfo is None:
                ref_now = ref_now.replace(tzinfo=timezone.utc)
            days_elapsed = max(0.0, (ref_now - tested_dt).total_seconds() / 86400.0)
        except ValueError:
            days_elapsed = 0.0
    decay_term = eff_beta * min(1.0, days_elapsed / max(0.1, eff_half_life))
    return round((1.0 - clamped) + decay_term, 4)


def _normalize_attempt_score(verdict: Optional[str], score: Optional[int]) -> float:
    """Map grading verdict/score to a normalized [0.0, 1.0] performance score."""
    if score is not None:
        return max(0.0, min(1.0, float(score) / 100.0))
    if verdict == "correct":
        return 1.0
    if verdict == "partial":
        return 0.5
    return 0.0


async def _upsert_mastery_target(
    conn: aiosqlite.Connection,
    *,
    conversation_id: str,
    target_type: str,
    target_id: str,
    verdict: str,
    normalized_score: float,
    tested_at: str,
    alpha: float,
) -> None:
    """Insert or EWMA-update a single module or chunk mastery record."""
    cur = await conn.execute(
        """
        SELECT id, mastery_score, attempt_count, wrong_count, consecutive_wrong
        FROM knowledge_mastery
        WHERE conversation_id = ? AND target_type = ? AND target_id = ?
        """,
        (conversation_id, target_type, target_id),
    )
    row = await cur.fetchone()
    is_wrong = verdict in ("incorrect", "partial")

    if row is None:
        await conn.execute(
            """
            INSERT INTO knowledge_mastery (
                id, conversation_id, target_type, target_id, mastery_score,
                attempt_count, wrong_count, consecutive_wrong, last_verdict,
                last_tested_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                conversation_id,
                target_type,
                target_id,
                round(normalized_score, 4),
                1 if is_wrong else 0,
                1 if is_wrong else 0,
                verdict,
                tested_at,
                tested_at,
            ),
        )
        return

    old_score = float(row["mastery_score"])
    new_score = round((1.0 - alpha) * old_score + alpha * normalized_score, 4)
    attempt_count = int(row["attempt_count"]) + 1
    wrong_count = int(row["wrong_count"]) + (1 if is_wrong else 0)
    consecutive_wrong = int(row["consecutive_wrong"]) + 1 if is_wrong else 0

    await conn.execute(
        """
        UPDATE knowledge_mastery
        SET mastery_score = ?,
            attempt_count = ?,
            wrong_count = ?,
            consecutive_wrong = ?,
            last_verdict = ?,
            last_tested_at = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (
            new_score,
            attempt_count,
            wrong_count,
            consecutive_wrong,
            verdict,
            tested_at,
            tested_at,
            row["id"],
        ),
    )


async def apply_mastery_update(
    conn: aiosqlite.Connection,
    *,
    conversation_id: str,
    attempt_id: str,
    module_id: Optional[str],
    source_chunk_ids: list[str],
    verdict: str,
    score: Optional[int],
    tested_at: str,
    alpha: Optional[float] = None,
) -> bool:
    """Atomically apply an EWMA mastery update once per graded attempt."""
    eff_alpha = (
        get_project_config().adaptive_recommendation.ewma_alpha
        if alpha is None
        else alpha
    )
    lock_cur = await conn.execute(
        "UPDATE question_attempts SET mastery_synced = 1 WHERE id = ? AND mastery_synced = 0",
        (attempt_id,),
    )
    if lock_cur.rowcount == 0:
        return False

    normalized = _normalize_attempt_score(verdict, score)
    if module_id:
        await _upsert_mastery_target(
            conn,
            conversation_id=conversation_id,
            target_type="module",
            target_id=str(module_id),
            verdict=verdict,
            normalized_score=normalized,
            tested_at=tested_at,
            alpha=eff_alpha,
        )

    for chunk_id in dict.fromkeys(cid for cid in source_chunk_ids if cid):
        await _upsert_mastery_target(
            conn,
            conversation_id=conversation_id,
            target_type="chunk",
            target_id=str(chunk_id),
            verdict=verdict,
            normalized_score=normalized,
            tested_at=tested_at,
            alpha=eff_alpha,
        )
    return True


async def backfill_conversation_mastery(
    conn: aiosqlite.Connection,
    conversation_id: str,
    *,
    alpha: Optional[float] = None,
) -> int:
    """Backfill EWMA mastery for historical graded attempts not yet synced."""
    pending_cur = await conn.execute(
        """
        SELECT a.id AS attempt_id, a.verdict, a.score,
               COALESCE(a.graded_at, a.submitted_at, qs.created_at) AS tested_at,
               q.module_id, q.source_chunk_ids
        FROM question_attempts a
        JOIN questions q ON q.id = a.question_id
        JOIN quiz_sets qs ON qs.id = q.quiz_set_id
        WHERE qs.conversation_id = ?
          AND a.grading_status = 'graded'
          AND a.verdict IS NOT NULL
          AND a.mastery_synced = 0
        ORDER BY COALESCE(a.graded_at, a.submitted_at, qs.created_at) ASC
        """,
        (conversation_id,),
    )
    rows = [dict(r) for r in await pending_cur.fetchall()]
    applied = 0
    for row in rows:
        chunk_ids = _parse_str_list(row.get("source_chunk_ids"))
        updated = await apply_mastery_update(
            conn,
            conversation_id=conversation_id,
            attempt_id=str(row["attempt_id"]),
            module_id=row.get("module_id"),
            source_chunk_ids=chunk_ids,
            verdict=str(row["verdict"]),
            score=row.get("score"),
            tested_at=str(row["tested_at"]),
            alpha=alpha,
        )
        if updated:
            applied += 1
    return applied


async def load_valid_mastery_map(
    conversation_id: str,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Return active module/chunk mastery records, filtering out deleted sources."""
    async with get_connection() as conn:
        synced = await backfill_conversation_mastery(conn, conversation_id)
        if synced > 0:
            await conn.commit()

        mod_cur = await conn.execute(
            "SELECT id, source_chunk_ids FROM knowledge_modules WHERE conversation_id = ?",
            (conversation_id,),
        )
        modules = [dict(r) for r in await mod_cur.fetchall()]
        valid_mod_ids = {str(m["id"]) for m in modules}
        valid_chunk_ids: set[str] = set()
        for m in modules:
            valid_chunk_ids.update(_parse_str_list(m.get("source_chunk_ids")))

        mastery_cur = await conn.execute(
            """
            SELECT target_type, target_id, mastery_score, attempt_count,
                   wrong_count, consecutive_wrong, last_verdict, last_tested_at
            FROM knowledge_mastery
            WHERE conversation_id = ?
            """,
            (conversation_id,),
        )
        rows = [dict(r) for r in await mastery_cur.fetchall()]

    result: dict[str, dict[str, dict[str, Any]]] = {"module": {}, "chunk": {}}
    for row in rows:
        t_type = str(row["target_type"])
        t_id = str(row["target_id"])
        if t_type == "module" and t_id in valid_mod_ids:
            result["module"][t_id] = row
        elif t_type == "chunk" and t_id in valid_chunk_ids:
            result["chunk"][t_id] = row
    return result


async def build_weakness_profile(conversation_id: str) -> dict[str, Any]:
    """Aggregate per-module mastery, missed rubric points, and recommended quiz weights."""
    async with get_connection() as conn:
        synced = await backfill_conversation_mastery(conn, conversation_id)
        if synced > 0:
            await conn.commit()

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

        mod_mastery_cur = await conn.execute(
            """
            SELECT target_id, mastery_score, attempt_count, consecutive_wrong, last_tested_at
            FROM knowledge_mastery
            WHERE conversation_id = ? AND target_type = 'module'
            """,
            (conversation_id,),
        )
        mod_mastery_by_id = {
            str(r["target_id"]): dict(r) for r in await mod_mastery_cur.fetchall()
        }

    agg: dict[str, dict[str, Any]] = {}
    agg_by_id: dict[str, dict[str, Any]] = {}
    for m in modules:
        item = {
            "module_id": m["id"],
            "module_title": m["title"],
            "answered_count": 0,
            "correct_count": 0,
            "score_sum": 0.0,
            "missed_counter": Counter(),
        }
        agg[m["title"]] = item
        agg_by_id[str(m["id"])] = item

    for r in rows:
        raw_mid = str(r.get("module_id") or "")
        title = r["module_title"]
        if raw_mid and raw_mid in agg_by_id:
            entry = agg_by_id[raw_mid]
        elif title in agg:
            entry = agg[title]
        elif not modules:
            agg[title] = {
                "module_id": r["module_id"],
                "module_title": title,
                "answered_count": 0,
                "correct_count": 0,
                "score_sum": 0.0,
                "missed_counter": Counter(),
            }
            entry = agg[title]
        else:
            # Skip attempts belonging to modules removed after document deletion/replan.
            continue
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

    rec_cfg = get_project_config().adaptive_recommendation
    module_profiles: list[dict[str, Any]] = []
    for entry in agg.values():
        answered = entry["answered_count"]
        correct = entry["correct_count"]
        accuracy = round(correct / answered, 4) if answered > 0 else 0.0
        avg_score = round(entry["score_sum"] / answered, 1) if answered > 0 else 0.0
        mod_id_str = str(entry["module_id"] or "")
        m_rec = mod_mastery_by_id.get(mod_id_str)

        mastery_score: Optional[float] = None
        consecutive_wrong = 0
        last_tested_at: Optional[str] = None

        if answered == 0 and m_rec is None:
            weight = 1.0
            level = "untested"
            priority_score = 0.75
        elif m_rec is not None:
            mastery_score = float(m_rec["mastery_score"])
            att_cnt = int(m_rec["attempt_count"])
            consecutive_wrong = int(m_rec["consecutive_wrong"])
            last_tested_at = str(m_rec["last_tested_at"])
            priority_score = compute_priority_score(mastery_score, last_tested_at)
            if mastery_score < rec_cfg.weak_threshold:
                weight = 1.6
                level = "weak"
            elif mastery_score < rec_cfg.mastered_threshold or att_cnt < 2:
                weight = 1.0
                level = "moderate"
            else:
                weight = 0.6
                level = "mastered"
        else:
            priority_score = round(1.0 - accuracy, 4)
            if accuracy < 0.6:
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
                "mastery_score": mastery_score,
                "priority_score": priority_score,
                "consecutive_wrong": consecutive_wrong,
                "last_tested_at": last_tested_at,
                "top_missed_points": top_missed,
            }
        )

    module_profiles.sort(
        key=lambda item: (-item["recommended_weight"], -item["priority_score"], item["accuracy"])
    )
    return {
        "conversation_id": conversation_id,
        "total_answered": sum(m["answered_count"] for m in module_profiles),
        "modules": module_profiles,
    }


def _allocate_integers_by_weights(total: int, weights: list[float]) -> list[int]:
    """Distribute an integer total across weights using the largest remainder method."""
    if total <= 0 or not weights:
        return [0] * len(weights)
    safe_weights = [max(0.0, float(w)) for w in weights]
    total_w = sum(safe_weights)
    if total_w <= 0.0:
        safe_weights = [1.0] * len(weights)
        total_w = float(len(weights))

    raw = [total * w / total_w for w in safe_weights]
    floors = [int(x) for x in raw]
    remainder = total - sum(floors)
    order = sorted(range(len(raw)), key=lambda idx: -(raw[idx] - floors[idx]))
    for idx in order[:remainder]:
        floors[idx] += 1
    return floors


async def compute_adaptive_allocation(
    conversation_id: str,
    total_count: int,
    *,
    allowed_module_ids: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Compute deterministic 60/25/15 (exploit/explore/review) module quotas."""
    profile = await build_weakness_profile(conversation_id)
    mastery_map = await load_valid_mastery_map(conversation_id)
    chunk_priorities = {
        cid: compute_priority_score(
            float(row["mastery_score"]), str(row["last_tested_at"])
        )
        for cid, row in mastery_map["chunk"].items()
    }

    allowed_set = {str(mid) for mid in allowed_module_ids} if allowed_module_ids else None
    candidates = [
        m
        for m in profile["modules"]
        if m.get("module_id")
        and (allowed_set is None or str(m["module_id"]) in allowed_set)
    ]
    if not candidates or total_count <= 0:
        return {
            "is_effective": False,
            "bucket_summary": {"exploit": 0, "explore": 0, "review": 0},
            "module_allocations": [],
            "chunk_priorities": chunk_priorities,
        }

    is_effective = any(int(m["answered_count"]) > 0 for m in candidates)
    if not is_effective:
        counts = _allocate_integers_by_weights(total_count, [1.0] * len(candidates))
        allocs = [
            {
                "module_id": str(m["module_id"]),
                "module_title": str(m["module_title"]),
                "count": cnt,
                "bucket": "explore",
                "priority_score": float(m["priority_score"]),
                "mastery_score": m["mastery_score"],
                "consecutive_wrong": int(m["consecutive_wrong"]),
            }
            for m, cnt in zip(candidates, counts)
            if cnt > 0
        ]
        return {
            "is_effective": False,
            "bucket_summary": {"exploit": 0, "explore": total_count, "review": 0},
            "module_allocations": allocs,
            "chunk_priorities": chunk_priorities,
        }

    exploit_mods: list[dict[str, Any]] = []
    explore_mods: list[dict[str, Any]] = []
    review_mods: list[dict[str, Any]] = []
    for m in candidates:
        if m["mastery_level"] == "untested":
            explore_mods.append(m)
        elif m["mastery_level"] == "mastered" and int(m["answered_count"]) >= 2:
            review_mods.append(m)
        else:
            exploit_mods.append(m)

    exploit_mods.sort(key=lambda m: -float(m["priority_score"]))
    review_mods.sort(key=lambda m: str(m.get("last_tested_at") or ""))

    rec_cfg = get_project_config().adaptive_recommendation
    q_exploit, q_explore, q_review = _allocate_integers_by_weights(
        total_count,
        [rec_cfg.exploit_ratio, rec_cfg.explore_ratio, rec_cfg.review_ratio],
    )

    buckets: dict[str, list[dict[str, Any]]] = {
        "exploit": exploit_mods,
        "explore": explore_mods,
        "review": review_mods,
    }
    quotas: dict[str, int] = {
        "exploit": q_exploit,
        "explore": q_explore,
        "review": q_review,
    }
    fallback_order = {
        "exploit": ("explore", "review"),
        "explore": ("exploit", "review"),
        "review": ("exploit", "explore"),
    }
    for b_name in ("exploit", "explore", "review"):
        if not buckets[b_name] and quotas[b_name] > 0:
            carry = quotas[b_name]
            quotas[b_name] = 0
            for target_b in fallback_order[b_name]:
                if buckets[target_b]:
                    quotas[target_b] += carry
                    break

    module_allocations: list[dict[str, Any]] = []
    for b_name in ("exploit", "explore", "review"):
        mods = buckets[b_name]
        q_val = quotas[b_name]
        if not mods or q_val <= 0:
            continue
        weights = (
            [1.0] * len(mods)
            if b_name == "explore"
            else [max(0.05, float(m["priority_score"])) for m in mods]
        )
        counts = _allocate_integers_by_weights(q_val, weights)
        for m, cnt in zip(mods, counts):
            if cnt > 0:
                module_allocations.append(
                    {
                        "module_id": str(m["module_id"]),
                        "module_title": str(m["module_title"]),
                        "count": cnt,
                        "bucket": b_name,
                        "priority_score": float(m["priority_score"]),
                        "mastery_score": m["mastery_score"],
                        "consecutive_wrong": int(m["consecutive_wrong"]),
                    }
                )

    module_allocations.sort(key=lambda item: (-int(item["count"]), -float(item["priority_score"])))
    return {
        "is_effective": True,
        "bucket_summary": quotas,
        "module_allocations": module_allocations,
        "chunk_priorities": chunk_priorities,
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

    mastery_map = await load_valid_mastery_map(conversation_id)
    chunk_priorities = {
        cid: compute_priority_score(
            float(row["mastery_score"]), str(row["last_tested_at"])
        )
        for cid, row in mastery_map["chunk"].items()
    }
    chunk_mastery_scores = {
        cid: float(row["mastery_score"])
        for cid, row in mastery_map["chunk"].items()
    }
    mod_mastery_map = mastery_map["module"]

    result: dict[str, dict[str, Any]] = {}
    for mid, bucket in per_mod.items():
        mod_state = mod_mastery_map.get(mid) or {}
        result[mid] = {
            "weak_chunk_counts": dict(bucket["weak_chunk_counts"]),
            "chunk_priorities": chunk_priorities,
            "chunk_mastery_scores": chunk_mastery_scores,
            "consecutive_wrong": int(mod_state.get("consecutive_wrong") or 0),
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
    consecutive_wrong = int(module_ctx.get("consecutive_wrong") or 0)
    if consecutive_wrong >= 2:
        lines.append(
            f"- 连续失分提醒：该模块近期已连续答错 {consecutive_wrong} 次，请优先从核心前置概念切入"
            "（可安排单选或填空题巩固基础），严禁照抄原题，务必通过反例辨析或新场景出变式题"
        )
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
