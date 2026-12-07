"""Step 4 Trace 审计预处理与量化统计脚本（纯只读解析 qa/traces.jsonl）。"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
from typing import Any


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _safe_json_loads(raw: str) -> Any | None:
    if not raw:
        return None
    cleaned = _strip_json_fences(raw)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return None


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * pct
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return float(ordered[lo])
    return float(ordered[lo] * (hi - idx) + ordered[hi] * (idx - lo))


def _extract_usage(resp: dict[str, Any]) -> dict[str, int]:
    usage = resp.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    prompt_details = usage.get("prompt_tokens_details") or {}
    cached_tokens = int(
        prompt_details.get("cached_tokens")
        or usage.get("prompt_cache_hit_tokens")
        or 0
    )
    comp_details = usage.get("completion_tokens_details") or {}
    reasoning_tokens = int(comp_details.get("reasoning_tokens") or 0)
    return {
        "prompt_tokens": prompt_tokens,
        "cached_tokens": cached_tokens,
        "completion_tokens": completion_tokens,
        "reasoning_tokens": reasoning_tokens,
    }


def _extract_field(text: str, label: str, next_labels: list[str]) -> str:
    pattern = rf"【{re.escape(label)}】\s*(.*?)"
    if next_labels:
        joined = "|".join(re.escape(lbl) for lbl in next_labels)
        pattern += rf"(?=\n【(?:{joined})】|\Z)"
    else:
        pattern += r"\Z"
    match = re.search(pattern, text, flags=re.DOTALL)
    return match.group(1).strip() if match else ""


def _extract_chunks_from_user_msg(user_text: str) -> dict[str, str]:
    chunks: dict[str, str] = {}
    matches = list(
        re.finditer(r"###\s*\[(C\d+)\]\s*([^\n]*)\n", user_text)
    )
    for idx, match in enumerate(matches):
        cid = match.group(1)
        header = match.group(2).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(user_text)
        body = user_text[start:end].strip()
        # 截断后续非切片段落（如【关联原文切片】之后的其他标签）
        next_tag = re.search(r"\n【[^】]+】", body)
        if next_tag:
            body = body[: next_tag.start()].strip()
        chunks[cid] = f"{header}\n{body}"
    return chunks


def _extract_module_name(user_text: str) -> str:
    m = re.search(r"【知识模块】\s*([^\n]+)", user_text)
    if m:
        return m.group(1).strip()
    m2 = re.search(r"模块[：:]\s*([^\n]+)", user_text)
    return m2.group(1).strip() if m2 else ""


def build_audit_packet(traces_path: Path) -> dict[str, Any]:
    rows = [
        json.loads(line)
        for line in traces_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    role_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for idx, row in enumerate(rows):
        role_buckets[str(row.get("role") or "unknown")].append({"index": idx, **row})

    role_stats: dict[str, Any] = {}
    total_prompt = 0
    total_cached = 0
    total_completion = 0
    total_reasoning = 0

    for role, items in sorted(role_buckets.items()):
        latencies = [float(x.get("latency_ms") or 0.0) for x in items]
        prompts = 0
        cached = 0
        completions = 0
        reasonings = 0
        non_200 = 0
        per_call = []
        for item in items:
            if int(item.get("status_code") or 0) != 200:
                non_200 += 1
            u = _extract_usage(item.get("response") or {})
            prompts += u["prompt_tokens"]
            cached += u["cached_tokens"]
            completions += u["completion_tokens"]
            reasonings += u["reasoning_tokens"]
            hit_rate = round(u["cached_tokens"] / u["prompt_tokens"], 4) if u["prompt_tokens"] else 0.0
            per_call.append(
                {
                    "trace_index": item["index"],
                    "latency_ms": round(float(item.get("latency_ms") or 0.0), 1),
                    "prompt_tokens": u["prompt_tokens"],
                    "cached_tokens": u["cached_tokens"],
                    "cache_hit_rate": hit_rate,
                    "completion_tokens": u["completion_tokens"],
                    "reasoning_tokens": u["reasoning_tokens"],
                }
            )
        total_prompt += prompts
        total_cached += cached
        total_completion += completions
        total_reasoning += reasonings
        role_stats[role] = {
            "calls": len(items),
            "non_200": non_200,
            "latency_ms_avg": round(sum(latencies) / len(latencies), 1),
            "latency_ms_p50": round(_percentile(latencies, 0.50), 1),
            "latency_ms_p95": round(_percentile(latencies, 0.95), 1),
            "latency_ms_max": round(max(latencies), 1),
            "prompt_tokens": prompts,
            "cached_tokens": cached,
            "cache_hit_rate": round(cached / prompts, 4) if prompts else 0.0,
            "completion_tokens": completions,
            "reasoning_tokens": reasonings,
            "reasoning_ratio": round(reasonings / completions, 4) if completions else 0.0,
            "per_call": per_call,
        }

    # 配对 agent2 与真正包含其题干的 reviewer（并发下不能按时间游标顺序盲配）
    agent2_items: list[dict[str, Any]] = []
    reviewer_records: list[tuple[int, str, dict[str, Any]]] = []
    for idx, row in enumerate(rows):
        if row.get("role") == "reviewer":
            rev_user = str((row.get("messages") or [{}])[-1].get("content") or "")
            msg = (row.get("response") or {}).get("choices", [{}])[0].get("message", {})
            parsed = _safe_json_loads(str(msg.get("content") or ""))
            reviewer_records.append((idx, rev_user, parsed if isinstance(parsed, dict) else {}))

    used_reviewer_indices: set[int] = set()
    total_generated_questions = 0
    for idx, row in enumerate(rows):
        if row.get("role") != "agent2":
            continue
        sys_text = str((row.get("messages") or [{}])[0].get("content") or "")
        user_text = str((row.get("messages") or [{}])[-1].get("content") or "")
        combined_ctx = f"{sys_text}\n{user_text}"
        chunks = _extract_chunks_from_user_msg(combined_ctx)
        module_name = _extract_module_name(combined_ctx)
        choice = (row.get("response") or {}).get("choices", [{}])[0]
        finish_reason = choice.get("finish_reason")
        msg = choice.get("message", {})
        raw_content = str(msg.get("content") or "")
        parsed = _safe_json_loads(raw_content)
        questions = parsed.get("questions", []) if isinstance(parsed, dict) else []
        total_generated_questions += len(questions)

        matched_rev_idx: int | None = None
        matched_reviews: dict[int, dict[str, Any]] = {}
        first_stem = str(questions[0].get("stem") or "") if questions else ""
        if first_stem:
            stem_probe = first_stem[:40]
            for rev_idx, rev_user, rev_payload in reviewer_records:
                if rev_idx > idx and rev_idx not in used_reviewer_indices and stem_probe in rev_user:
                    matched_rev_idx = rev_idx
                    used_reviewer_indices.add(rev_idx)
                    for r in rev_payload.get("reviews") or []:
                        if isinstance(r, dict) and "index" in r:
                            matched_reviews[int(r["index"])] = r
                    break

        q_entries = []
        for q_i, q in enumerate(questions):
            src_ids = q.get("source_chunk_ids") or []
            src_texts = {cid: chunks.get(cid, "[未在当次用户消息切片中找到]")[:900] for cid in src_ids}
            rev = matched_reviews.get(q_i) or {}
            q_entries.append(
                {
                    "index_in_batch": q_i,
                    "question_type": q.get("question_type"),
                    "stem": q.get("stem"),
                    "options": q.get("options"),
                    "correct_answer": q.get("correct_answer"),
                    "answer_hint": q.get("answer_hint"),
                    "source_chunk_ids": src_ids,
                    "source_excerpts": src_texts,
                    "reviewer_passed": rev.get("passed"),
                    "reviewer_reason": rev.get("rejection_reason"),
                }
            )

        agent2_items.append(
            {
                "trace_index": idx,
                "reviewer_trace_index": matched_rev_idx,
                "module": module_name,
                "finish_reason": finish_reason,
                "json_valid": parsed is not None,
                "usage": _extract_usage(row.get("response") or {}),
                "latency_ms": round(float(row.get("latency_ms") or 0.0), 1),
                "question_count": len(questions),
                "available_chunk_ids": list(chunks.keys()),
                "questions": q_entries,
            }
        )

    # 提取 agent3 批改记录
    agent3_items: list[dict[str, Any]] = []
    all_labels = ["题型", "题干", "选项", "标准答案", "答案线索", "用户作答", "核心知识点"]
    for idx, row in enumerate(rows):
        if row.get("role") != "agent3":
            continue
        user_text = str((row.get("messages") or [{}])[-1].get("content") or "")
        msg = (row.get("response") or {}).get("choices", [{}])[0].get("message", {})
        parsed = _safe_json_loads(str(msg.get("content") or "")) or {}
        agent3_items.append(
            {
                "trace_index": idx,
                "latency_ms": round(float(row.get("latency_ms") or 0.0), 1),
                "usage": _extract_usage(row.get("response") or {}),
                "question_type": _extract_field(user_text, "题型", all_labels),
                "stem": _extract_field(user_text, "题干", all_labels),
                "correct_answer": _extract_field(user_text, "标准答案", all_labels),
                "answer_hint": _extract_field(user_text, "答案线索", all_labels),
                "user_answer": _extract_field(user_text, "用户作答", all_labels),
                "verdict": parsed.get("verdict"),
                "score": parsed.get("score"),
                "explanation": parsed.get("explanation"),
                "hit_points": parsed.get("hit_points"),
                "missing_points": parsed.get("missing_points"),
            }
        )

    # 提取 planner / chat / profiler 概览
    control_items: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        role = str(row.get("role") or "")
        if role not in {"agent1_planner", "agent1_chat", "reference_profiler"}:
            continue
        msg = (row.get("response") or {}).get("choices", [{}])[0].get("message", {})
        tool_calls = msg.get("tool_calls") or []
        content = str(msg.get("content") or "")
        control_items.append(
            {
                "trace_index": idx,
                "role": role,
                "latency_ms": round(float(row.get("latency_ms") or 0.0), 1),
                "usage": _extract_usage(row.get("response") or {}),
                "tool_calls": [
                    {
                        "name": (tc.get("function") or {}).get("name"),
                        "arguments_preview": str((tc.get("function") or {}).get("arguments") or "")[:300],
                    }
                    for tc in tool_calls
                ],
                "content_preview": content[:300],
                "json_valid": _safe_json_loads(content) is not None if role != "agent1_chat" else None,
            }
        )

    a2_tokens = (
        role_stats.get("agent2", {}).get("prompt_tokens", 0)
        + role_stats.get("agent2", {}).get("completion_tokens", 0)
        + role_stats.get("reviewer", {}).get("prompt_tokens", 0)
        + role_stats.get("reviewer", {}).get("completion_tokens", 0)
    )
    a3_calls = role_stats.get("agent3", {}).get("calls", 0)
    a3_tokens = role_stats.get("agent3", {}).get("prompt_tokens", 0) + role_stats.get("agent3", {}).get("completion_tokens", 0)

    return {
        "traces_file": str(traces_path),
        "total_calls": len(rows),
        "total_tokens": {
            "prompt_tokens": total_prompt,
            "cached_tokens": total_cached,
            "cache_hit_rate": round(total_cached / total_prompt, 4) if total_prompt else 0.0,
            "completion_tokens": total_completion,
            "reasoning_tokens": total_reasoning,
            "reasoning_ratio": round(total_reasoning / total_completion, 4) if total_completion else 0.0,
        },
        "unit_economics": {
            "total_generated_questions_in_agent2": total_generated_questions,
            "tokens_per_generated_question_incl_reviewer": round(a2_tokens / total_generated_questions, 1)
            if total_generated_questions
            else 0.0,
            "tokens_per_agent3_grading": round(a3_tokens / a3_calls, 1) if a3_calls else 0.0,
        },
        "role_stats": role_stats,
        "agent2_items": agent2_items,
        "agent3_items": agent3_items,
        "control_items": control_items,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit DOC2Drill LLM traces")
    parser.add_argument("--traces", default="qa/traces.jsonl")
    parser.add_argument("--out", default="qa/audit_packet.json")
    args = parser.parse_args()

    traces_path = Path(args.traces)
    packet = build_audit_packet(traces_path)
    out_path = Path(args.out)
    out_path.write_text(json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Total calls: {packet['total_calls']}")
    print("Total tokens:", json.dumps(packet["total_tokens"], ensure_ascii=False))
    print("Unit economics:", json.dumps(packet["unit_economics"], ensure_ascii=False))
    for role, st in packet["role_stats"].items():
        print(
            f"  {role:18s} calls={st['calls']:2d} avg_ms={st['latency_ms_avg']:7.1f} "
            f"p95_ms={st['latency_ms_p95']:7.1f} prompt={st['prompt_tokens']:6d} "
            f"cached={st['cached_tokens']:6d} hit={st['cache_hit_rate']:.2%} "
            f"comp={st['completion_tokens']:5d} reason={st['reasoning_tokens']:5d} ({st['reasoning_ratio']:.1%})"
        )


if __name__ == "__main__":
    main()
