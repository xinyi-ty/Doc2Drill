"""Step 3 real-LLM semantic QA suite via zero-intrusion qa/trace_proxy.py."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from qa.harness import (
    IsolatedBackendProcess,
    find_free_port,
    resolve_backend_python,
)

QA_DIR = Path(__file__).resolve().parent
TRACE_PATH = QA_DIR / "traces.jsonl"
REPORT_PATH = QA_DIR / "semantic_report.json"
BUG_REPORT_PATH = QA_DIR / "BUG_REPORT.md"
ADV_FIXTURE_PATH = QA_DIR / "fixtures" / "grading_adversarial.json"

ML_DIR = Path(r"D:\QQ文件\2026_Machine_Learning")
DOCS_DIR = ROOT_DIR / "docs"


@dataclass
class EvalFinding:
    section: str
    passed: bool
    summary: str
    metrics: dict[str, Any]


def _load_env_llm() -> tuple[str, str, str]:
    env_vals: dict[str, str] = {}
    env_file = ROOT_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            env_vals[k.strip()] = v.strip().strip('"').strip("'")
    base_url = os.environ.get("LLM_BASE_URL") or env_vals.get("LLM_BASE_URL", "https://api.openai.com/v1")
    api_key = os.environ.get("LLM_API_KEY") or env_vals.get("LLM_API_KEY", "")
    model = os.environ.get("LLM_DEFAULT_MODEL") or env_vals.get("LLM_DEFAULT_MODEL", "gpt-4o-mini")
    if not api_key:
        raise RuntimeError("Missing LLM_API_KEY in .env or environment")
    return base_url, api_key, model


def _append_bug(title: str, severity: str, stage: str, expected: str, actual: str, evidence: str) -> None:
    text = BUG_REPORT_PATH.read_text(encoding="utf-8") if BUG_REPORT_PATH.exists() else ""
    nums = [int(m) for m in re.findall(r"\[BUG-(\d+)\]", text)]
    nxt = (max(nums) + 1) if nums else 1
    bug_id = f"BUG-{nxt:03d}"
    entry = (
        f"\n### [{bug_id}] {title}（{severity}）\n"
        f"- 发现阶段：{stage}\n"
        f"- 复现脚本与命令：`backend\\.venv\\Scripts\\python.exe qa\\eval_semantic.py`\n"
        f"- 期望行为：{expected}\n"
        f"- 实际行为：{actual}\n"
        f"- 现场证据：\n```text\n{evidence[:2000]}\n```\n"
        f"- 状态：待确认\n"
    )
    with BUG_REPORT_PATH.open("a", encoding="utf-8") as fh:
        fh.write(entry)


async def _upload_file(
    client: httpx.AsyncClient,
    base_url: str,
    conv_id: str,
    filename: str,
    raw_bytes: bytes,
    mime: str,
    *,
    doc_role: str = "study_material",
    skip_planning: bool = True,
) -> dict[str, Any]:
    res = await client.post(
        f"{base_url}/api/conversations/{conv_id}/documents",
        files={"files": (filename, raw_bytes, mime)},
        data={"doc_role": doc_role, "skip_planning": "true" if skip_planning else "false"},
    )
    assert res.status_code == 200, f"Upload {filename} failed: {res.status_code} {res.text}"
    return res.json()


async def _wait_planning_ready(
    client: httpx.AsyncClient, base_url: str, conv_id: str, timeout_sec: float = 120.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        det = (await client.get(f"{base_url}/api/conversations/{conv_id}/detail")).json()
        st = det["conversation"]["planning_status"]
        if st == "ready":
            return det
        if st == "failed":
            raise AssertionError(f"Planning failed: {det['conversation'].get('planning_error')}")
        await asyncio.sleep(1.0)
    raise AssertionError("Planning timed out")


async def _poll_quiz_done(
    client: httpx.AsyncClient, base_url: str, qs_id: str, timeout_sec: float = 180.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        res = await client.get(f"{base_url}/api/quiz-sets/{qs_id}")
        assert res.status_code == 200
        last = res.json()
        if last["quiz_set"]["status"] in {"ready", "partial_failed", "failed"}:
            return last
        await asyncio.sleep(1.2)
    raise AssertionError(f"Quiz {qs_id} timed out: {last.get('quiz_set')}")


async def run_eval_a_and_b(client: httpx.AsyncClient, base_url: str) -> tuple[EvalFinding, EvalFinding]:
    """Eval A: Real ML PPTX + long composite doc + ref bank planning; Eval B: 20-Q mixed gen."""
    conv = (await client.post(f"{base_url}/api/conversations", json={"title": "Step3-ML-LongDoc"})).json()
    cid = conv["id"]

    pptx1 = DOCS_DIR / "PartB_03_分布式系统与微服务设计.pptx"
    pdf1 = DOCS_DIR / "PartB_01_操作系统与并发架构.pdf"
    ref_md = DOCS_DIR / "PartB_参考真题库.md"

    long_parts = [
        (DOCS_DIR / "PartB_05_计算机网络与安全协议.md").read_text(encoding="utf-8"),
        (DOCS_DIR / "PartB_06_Python后端与高并发工程.md").read_text(encoding="utf-8"),
        (DOCS_DIR / "PartB_07_系统设计经典案例集.md").read_text(encoding="utf-8"),
        (
            "\n\n# 末尾检验专题：Raft 分布式共识与日志复制\n"
            "Raft 将共识拆分为领导人选举（Leader Election）、日志复制（Log Replication）与安全性保障。"
            "任期（Term）单调递增，跟随者在选举超时（Election Timeout）内未收到心跳会转为候选人发起投票。"
            "只有包含全部已提交日志的候选人才能当选 Leader，且已提交条目满足 Leader Completeness 性质。\n"
        ),
    ]
    long_doc_bytes = "\n\n".join(long_parts).encode("utf-8")

    await _upload_file(
        client, base_url, cid, ref_md.name, ref_md.read_bytes(), "text/markdown",
        doc_role="reference_bank", skip_planning=False,
    )
    if pptx1.exists():
        await _upload_file(
            client, base_url, cid, pptx1.name, pptx1.read_bytes(),
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            skip_planning=True,
        )
    if pdf1.exists():
        await _upload_file(
            client, base_url, cid, pdf1.name, pdf1.read_bytes(),
            "application/pdf",
            skip_planning=True,
        )
    await _upload_file(
        client, base_url, cid, "composite_long_with_raft_tail.md", long_doc_bytes, "text/markdown",
        skip_planning=False,
    )

    detail = await _wait_planning_ready(client, base_url, cid, timeout_sec=150.0)
    modules = detail["modules"]
    ref_profile = detail.get("reference_profile")
    mod_titles_and_sums = " ".join(f"{m['title']} {m['summary']}" for m in modules)
    tail_covered = any(kw in mod_titles_and_sums for kw in ("Raft", "共识", "分布式", "日志"))
    ml_covered = any(kw in mod_titles_and_sums for kw in ("微服务", "分布式", "并发", "操作系统", "事务"))

    a_passed = len(modules) >= 2 and ref_profile is not None and ml_covered
    if not tail_covered:
        _append_bug(
            title="长文档末尾章节在模块规划中被遗漏（Lost in the Middle）",
            severity="P1",
            stage="Step 3 语义评测（Eval A）",
            expected="规划模块应覆盖文档末尾独立专题（Raft 共识）",
            actual=f"模块标题列表：{[m['title'] for m in modules]}",
            evidence=json.dumps([m["title"] for m in modules], ensure_ascii=False),
        )
    eval_a = EvalFinding(
        section="Eval A: 真实课件 + 长文档规划与参考库提炼",
        passed=a_passed and tail_covered,
        summary=f"规划模块 {len(modules)} 个；ML覆盖={ml_covered}；末尾Raft覆盖={tail_covered}；参考库提炼={ref_profile is not None}",
        metrics={
            "total_chars": detail["total_char_count"],
            "module_count": len(modules),
            "module_titles": [m["title"] for m in modules],
            "tail_covered": tail_covered,
            "ml_covered": ml_covered,
            "has_ref_profile": ref_profile is not None,
        },
    )

    # Eval B: 20-question mixed quiz generation
    chat_res = await client.post(
        f"{base_url}/api/conversations/{cid}/chat",
        json={
            "message": "请综合当前全部资料（包括机器学习和计算机网络/分布式末尾章节），出一套 20 道练习题，包含单选题、多选题、填空题和简答题。",
            "use_weakness_recommendation": False,
        },
    )
    assert chat_res.status_code == 200, f"Eval B chat failed: {chat_res.status_code} {chat_res.text}"
    qs_meta = chat_res.json().get("quiz_set")
    assert qs_meta is not None, f"Agent 1 did not dispatch quiz: {chat_res.json()['assistant_message']['content']}"

    qs_detail = await _poll_quiz_done(client, base_url, qs_meta["id"], timeout_sec=180.0)
    qs = qs_detail["quiz_set"]
    questions = qs_detail["questions"]
    actual_cnt = len(questions)
    requested_cnt = int(qs["total_count"])

    ref_lines = [
        ln.strip()
        for ln in ref_md.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    max_ref_sim = 0.0
    for q in questions:
        for r_ln in ref_lines:
            sim = SequenceMatcher(None, q["stem"], r_ln).ratio()
            max_ref_sim = max(max_ref_sim, sim)

    hint_lens = [len(str(q.get("answer_hint") or "")) for q in questions]
    avg_hint_len = round(sum(hint_lens) / len(hint_lens), 1) if hint_lens else 0.0

    if actual_cnt < requested_cnt and qs["status"] == "ready":
        _append_bug(
            title="去重或审校丢题后题集仍标记 ready 且实际题数少于 total_count",
            severity="P1",
            stage="Step 3 语义评测（Eval B）",
            expected=f"实际落库题数应等于请求总数 {requested_cnt}，或明确标示部分完成并修正 total_count",
            actual=f"status={qs['status']}, total_count={requested_cnt}, 实际={actual_cnt}",
            evidence=json.dumps(qs, ensure_ascii=False),
        )

    eval_b = EvalFinding(
        section="Eval B: Agent 2 20题混合生成与查重观察",
        passed=(qs["status"] == "ready" and actual_cnt == requested_cnt and max_ref_sim < 0.78),
        summary=f"status={qs['status']}, 请求={requested_cnt}, 实际={actual_cnt}, 审校拦截={qs['review_rejected_count']}, 参考库最高相似度={max_ref_sim:.2f}, 平均线索字数={avg_hint_len}",
        metrics={
            "status": qs["status"],
            "requested_count": requested_cnt,
            "actual_count": actual_cnt,
            "review_rejected_count": qs["review_rejected_count"],
            "review_discarded_count": qs["review_discarded_count"],
            "max_ref_similarity": round(max_ref_sim, 3),
            "avg_hint_chars": avg_hint_len,
        },
    )
    return eval_a, eval_b


async def run_eval_c_grading_adversarial(
    client: httpx.AsyncClient, base_url: str, db_path: Path
) -> EvalFinding:
    """Eval C: 15-item adversarial grading rubric benchmark against real Agent 3."""
    cases = json.loads(ADV_FIXTURE_PATH.read_text(encoding="utf-8"))
    conv = (await client.post(f"{base_url}/api/conversations", json={"title": "Step3-Agent3-Adv"})).json()
    cid = conv["id"]
    qs_id = str(uuid.uuid4())
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO quiz_sets (id, conversation_id, title, total_count, status, created_at) VALUES (?, ?, 'Adversarial15', ?, 'ready', ?)",
        (qs_id, cid, len(cases), now),
    )
    q_ids: list[str] = []
    for idx, c in enumerate(cases):
        qid = str(uuid.uuid4())
        q_ids.append(qid)
        conn.execute(
            """
            INSERT INTO questions (
                id, quiz_set_id, module_title, question_type, stem,
                correct_answer, answer_hint, rubric_points, source_chunk_ids, sort_order
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', ?)
            """,
            (
                qid,
                qs_id,
                c["module_title"],
                c["question_type"],
                c["stem"],
                json.dumps(c["correct_answer"], ensure_ascii=False),
                c["answer_hint"],
                json.dumps(c["rubric_points"], ensure_ascii=False),
                idx,
            ),
        )
        conn.execute(
            "INSERT INTO question_attempts (id, question_id, quiz_set_id, grading_status) VALUES (?, ?, ?, 'unanswered')",
            (str(uuid.uuid4()), qid, qs_id),
        )
    conn.commit()
    conn.close()

    for qid, c in zip(q_ids, cases):
        res = await client.post(
            f"{base_url}/api/quiz-sets/{qs_id}/questions/{qid}/submit",
            json={"user_answer": c["user_answer"]},
        )
        assert res.status_code == 200, res.text

    # Poll all 15 attempts until graded/failed
    final_qs: dict[str, Any] = {}
    for _ in range(120):
        final_qs = (await client.get(f"{base_url}/api/quiz-sets/{qs_id}")).json()
        if all(q["attempt"]["grading_status"] in {"graded", "failed"} for q in final_qs["questions"]):
            break
        await asyncio.sleep(1.0)

    q_by_id = {q["id"]: q for q in final_qs["questions"]}
    rows_out: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []
    for qid, c in zip(q_ids, cases):
        att = q_by_id[qid]["attempt"]
        score = int(att["score"] or 0)
        verdict = str(att["verdict"] or "")
        ok = (
            att["grading_status"] == "graded"
            and verdict in c["expected_verdicts"]
            and c["min_score"] <= score <= c["max_score"]
        )
        item = {
            "id": c["id"],
            "category": c["category"],
            "expected": f"{c['expected_verdicts']} [{c['min_score']}..{c['max_score']}]",
            "actual": f"{verdict} ({score})",
            "ok": ok,
        }
        rows_out.append(item)
        if not ok:
            mismatches.append({**item, "explanation": att.get("explanation")})

    if mismatches:
        _append_bug(
            title=f"Agent 3 对抗判分存在 {len(mismatches)}/15 题偏离预期（含注入/等价/废话校验）",
            severity="P1",
            stage="Step 3 语义评测（Eval C）",
            expected="15 组对抗样本 verdict 与分数区间全部命中",
            actual=f"命中 {15 - len(mismatches)}/15，偏离列表：{[m['id'] for m in mismatches]}",
            evidence=json.dumps(mismatches, ensure_ascii=False, indent=2),
        )

    return EvalFinding(
        section="Eval C: Agent 3 15题批改边界对抗",
        passed=len(mismatches) == 0,
        summary=f"一致率 {15 - len(mismatches)}/15 ({round((15 - len(mismatches)) / 15 * 100, 1)}%)",
        metrics={"items": rows_out, "mismatch_count": len(mismatches)},
    )


async def run_eval_d_adaptive_loop(
    client: httpx.AsyncClient, base_url: str, db_path: Path
) -> EvalFinding:
    """Eval D: 3-round adaptive recommendation closed loop with real LLM."""
    conv = (await client.post(f"{base_url}/api/conversations", json={"title": "Step3-Adaptive-Loop"})).json()
    cid = conv["id"]

    doc_parts = [
        ("01_ml_basics.md", (DOCS_DIR / "PartB_10_机器学习与大模型基础.md").read_text(encoding="utf-8")),
        ("02_algo.md", (DOCS_DIR / "PartB_04_算法与数据结构精讲.md").read_text(encoding="utf-8")),
        ("03_network.md", (DOCS_DIR / "PartB_05_计算机网络与安全协议.md").read_text(encoding="utf-8")),
    ]
    for idx, (fname, txt) in enumerate(doc_parts):
        await _upload_file(
            client, base_url, cid, fname, txt.encode("utf-8"), "text/markdown",
            skip_planning=(idx < len(doc_parts) - 1),
        )
    detail = await _wait_planning_ready(client, base_url, cid, timeout_sec=120.0)
    mods = detail["modules"]
    assert len(mods) >= 2, f"Expected >=2 planned modules, got {len(mods)}"
    target_mod_title = mods[0]["title"]

    # Round 1: Toggle OFF -> normal balanced quiz, record errors on module 0
    r1 = await client.post(
        f"{base_url}/api/conversations/{cid}/chat",
        json={
            "message": "请按各模块均衡出 6 道单选题（每个模块均匀分配，不要偏向某个模块）。",
            "use_weakness_recommendation": False,
        },
    )
    assert r1.status_code == 200
    qs1_meta = r1.json().get("quiz_set")
    assert qs1_meta is not None
    assert qs1_meta.get("recommendation_note", "") == ""
    qs1_detail = await _poll_quiz_done(client, base_url, qs1_meta["id"], timeout_sec=120.0)

    # Answer module 0 wrong, others right
    for q in qs1_detail["questions"]:
        is_target = q["module_title"] == target_mod_title or q["module_id"] == mods[0]["id"]
        wrong_opt = next((opt[0] for opt in (q.get("options") or ["B"]) if not str(q["correct_answer"]).startswith(opt[0])), "B")
        ans = wrong_opt if is_target else q["correct_answer"]
        await client.post(
            f"{base_url}/api/quiz-sets/{qs1_meta['id']}/questions/{q['id']}/submit",
            json={"user_answer": ans},
        )

    # Wait for any grading jobs to settle
    for _ in range(40):
        cur = (await client.get(f"{base_url}/api/quiz-sets/{qs1_meta['id']}")).json()
        if all(q["attempt"]["grading_status"] == "graded" for q in cur["questions"]):
            break
        await asyncio.sleep(0.5)

    # Round 2: Toggle ON -> adaptive 10-Q reinforcement
    r2 = await client.post(
        f"{base_url}/api/conversations/{cid}/chat",
        json={
            "message": "请综合所有模块出 10 道智能巩固练习题，重点强化我的薄弱点。",
            "use_weakness_recommendation": True,
        },
    )
    assert r2.status_code == 200
    qs2_meta = r2.json().get("quiz_set")
    assert qs2_meta is not None
    qs2_detail = await _poll_quiz_done(client, base_url, qs2_meta["id"], timeout_sec=150.0)
    r2_counts: dict[str, int] = {}
    for q in qs2_detail["questions"]:
        r2_counts[q["module_title"]] = r2_counts.get(q["module_title"], 0) + 1
    r2_target_cnt = r2_counts.get(target_mod_title, 0)
    r2_note = qs2_detail["quiz_set"].get("recommendation_note", "")

    # Round 3: Simulate 4 consecutive corrects on target_mod to anneal EWMA -> request 10 Q again
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE knowledge_mastery SET mastery_score = 0.92, attempt_count = 6, consecutive_wrong = 0 WHERE conversation_id = ? AND target_type = 'module' AND target_id = ?",
        (cid, mods[0]["id"]),
    )
    conn.commit()
    conn.close()

    r3 = await client.post(
        f"{base_url}/api/conversations/{cid}/chat",
        json={
            "message": "请再综合所有模块出 10 道巩固练习题。",
            "use_weakness_recommendation": True,
        },
    )
    assert r3.status_code == 200
    qs3_meta = r3.json().get("quiz_set")
    assert qs3_meta is not None
    qs3_detail = await _poll_quiz_done(client, base_url, qs3_meta["id"], timeout_sec=150.0)
    r3_counts: dict[str, int] = {}
    for q in qs3_detail["questions"]:
        r3_counts[q["module_title"]] = r3_counts.get(q["module_title"], 0) + 1
    r3_target_cnt = r3_counts.get(target_mod_title, 0)

    passed = bool(r2_note) and r2_target_cnt >= r3_target_cnt
    return EvalFinding(
        section="Eval D: 三轮自适应推荐闭环与开关联动",
        passed=passed,
        summary=f"目标模块[{target_mod_title}] R2强化题数={r2_target_cnt} -> 退火后R3题数={r3_target_cnt}; R2理由={r2_note}",
        metrics={
            "r1_note": qs1_meta.get("recommendation_note", ""),
            "r2_counts": r2_counts,
            "r2_note": r2_note,
            "r3_counts": r3_counts,
        },
    )


def _summarize_traces() -> dict[str, Any]:
    if not TRACE_PATH.exists():
        return {"calls": 0}
    lines = [json.loads(ln) for ln in TRACE_PATH.read_text(encoding="utf-8").splitlines() if ln.strip()]
    total_in = 0
    total_cached = 0
    total_out = 0
    by_role: dict[str, int] = {}
    for entry in lines:
        role = str(entry.get("role") or "unknown")
        by_role[role] = by_role.get(role, 0) + 1
        usage = entry.get("usage") or (entry.get("response") or {}).get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or 0)
        out_tok = int(usage.get("completion_tokens") or 0)
        cached = int(usage.get("prompt_cache_hit_tokens") or 0)
        if cached == 0 and isinstance(usage.get("prompt_tokens_details"), dict):
            cached = int(usage["prompt_tokens_details"].get("cached_tokens") or 0)
        total_in += in_tok
        total_cached += cached
        total_out += out_tok
    hit_rate = round(total_cached / total_in, 4) if total_in > 0 else 0.0
    return {
        "total_calls": len(lines),
        "by_role": by_role,
        "input_tokens": total_in,
        "cached_tokens": total_cached,
        "output_tokens": total_out,
        "cache_hit_rate": hit_rate,
    }


async def _run_all(proxy_url: str, api_key: str, model: str) -> int:
    findings: list[EvalFinding] = []
    with IsolatedBackendProcess(
        llm_base_url=proxy_url,
        llm_api_key=api_key,
        llm_model=model,
    ) as backend:
        async with httpx.AsyncClient(timeout=180.0, trust_env=False) as client:
            try:
                ea, eb = await run_eval_a_and_b(client, backend.base_url)
                findings.extend([ea, eb])
            except (AssertionError, httpx.HTTPError, KeyError, ValueError) as exc:
                findings.append(
                    EvalFinding("Eval A/B: 规划与出题", False, f"异常中断: {exc}", {})
                )
            try:
                ec = await run_eval_c_grading_adversarial(client, backend.base_url, backend.db_path)
                findings.append(ec)
            except (AssertionError, httpx.HTTPError, KeyError, ValueError) as exc:
                findings.append(
                    EvalFinding("Eval C: Agent 3 15题批改对抗", False, f"异常中断: {exc}", {})
                )
            try:
                ed = await run_eval_d_adaptive_loop(client, backend.base_url, backend.db_path)
                findings.append(ed)
            except (AssertionError, httpx.HTTPError, KeyError, ValueError) as exc:
                findings.append(
                    EvalFinding("Eval D: 三轮自适应推荐闭环", False, f"异常中断: {exc}", {})
                )

    trace_stats = _summarize_traces()
    report = {
        "findings": [asdict(f) for f in findings],
        "trace_stats": trace_stats,
    }
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== Step 3 Real-LLM Semantic QA Summary ===")
    for f in findings:
        mark = "PASS" if f.passed else "FAIL"
        print(f"[{mark}] {f.section} -> {f.summary}")
    print(f"\nTrace Stats: {json.dumps(trace_stats, ensure_ascii=False)}")
    return 0 if all(f.passed for f in findings) else 1


def main() -> int:
    upstream_url, api_key, model = _load_env_llm()
    if TRACE_PATH.exists():
        TRACE_PATH.unlink()

    proxy_port = find_free_port()
    proxy_env = os.environ.copy()
    proxy_env["QA_UPSTREAM_LLM_BASE_URL"] = upstream_url
    proxy_env["QA_TRACE_LOG_PATH"] = str(TRACE_PATH)
    proxy_proc = subprocess.Popen(
        [
            resolve_backend_python(),
            "-m",
            "uvicorn",
            "qa.trace_proxy:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(proxy_port),
        ],
        cwd=str(ROOT_DIR),
        env=proxy_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    proxy_url = f"http://127.0.0.1:{proxy_port}/v1"
    try:
        with httpx.Client(timeout=2.0, trust_env=False) as c:
            for _ in range(40):
                try:
                    if c.get(f"http://127.0.0.1:{proxy_port}/docs").status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.1)
        return asyncio.run(_run_all(proxy_url, api_key, model))
    finally:
        proxy_proc.terminate()
        try:
            proxy_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proxy_proc.kill()
            proxy_proc.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
