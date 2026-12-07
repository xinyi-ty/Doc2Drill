"""Step 2 zero-cost chaos & concurrency QA suite using Fake OpenAI Server."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from dataclasses import dataclass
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

BUG_REPORT_PATH = Path(__file__).resolve().parent / "BUG_REPORT.md"


@dataclass
class ScenarioResult:
    name: str
    passed: bool
    detail: str
    elapsed_sec: float


def _next_bug_id() -> str:
    text = BUG_REPORT_PATH.read_text(encoding="utf-8") if BUG_REPORT_PATH.exists() else ""
    nums = [int(m) for m in re.findall(r"\[BUG-(\d+)\]", text)]
    nxt = (max(nums) + 1) if nums else 1
    return f"BUG-{nxt:03d}"


def _append_bug_report(
    *,
    title: str,
    severity: str,
    scenario: str,
    expected: str,
    actual: str,
    evidence: str,
) -> str:
    bug_id = _next_bug_id()
    entry = (
        f"\n### [{bug_id}] {title}（{severity}）\n"
        f"- 发现阶段：Step 2 混沌测试（{scenario}）\n"
        f"- 复现脚本与命令：`backend\\.venv\\Scripts\\python.exe qa\\eval_chaos.py`\n"
        f"- 期望行为：{expected}\n"
        f"- 实际行为：{actual}\n"
        f"- 现场证据：\n```text\n{evidence[:1800]}\n```\n"
        f"- 状态：待确认\n"
    )
    with BUG_REPORT_PATH.open("a", encoding="utf-8") as fh:
        fh.write(entry)
    return bug_id


async def _upload_and_wait_ready(
    client: httpx.AsyncClient, base_url: str, conv_id: str, filename: str, content: str
) -> str:
    files = {"files": (filename, content.encode("utf-8"), "text/markdown")}
    data = {"doc_role": "study_material", "skip_planning": "false"}
    up = await client.post(
        f"{base_url}/api/conversations/{conv_id}/documents", files=files, data=data
    )
    assert up.status_code == 200, f"Upload failed: {up.status_code} {up.text}"
    docs = up.json()["documents"]
    doc_id = str(docs[-1]["id"])

    for _ in range(80):
        det = await client.get(f"{base_url}/api/conversations/{conv_id}/detail")
        assert det.status_code == 200
        status = det.json()["conversation"]["planning_status"]
        if status == "ready":
            return doc_id
        if status == "failed":
            raise AssertionError(f"Planning failed: {det.json()['conversation']}")
        await asyncio.sleep(0.15)
    raise AssertionError("Planning timed out")


async def _dispatch_via_chat(
    client: httpx.AsyncClient, base_url: str, conv_id: str, marker: str
) -> str:
    res = await client.post(
        f"{base_url}/api/conversations/{conv_id}/chat",
        json={"message": f"请出题 {marker}"},
    )
    assert res.status_code == 200, f"Chat dispatch failed: {res.status_code} {res.text}"
    qs = res.json().get("quiz_set")
    assert qs is not None, f"No quiz_set returned: {res.json()}"
    return str(qs["id"])


async def _poll_quiz_until(
    client: httpx.AsyncClient,
    base_url: str,
    qs_id: str,
    statuses: set[str],
    timeout_sec: float = 25.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        res = await client.get(f"{base_url}/api/quiz-sets/{qs_id}")
        assert res.status_code == 200, f"GET quiz_set failed: {res.status_code} {res.text}"
        last_body = res.json()
        if last_body["quiz_set"]["status"] in statuses:
            return last_body
        await asyncio.sleep(0.15)
    raise AssertionError(f"Quiz {qs_id} did not reach {statuses}; last={last_body.get('quiz_set')}")


async def run_all_scenarios(fake_url: str) -> list[ScenarioResult]:
    results: list[ScenarioResult] = []
    fake_base = fake_url.removesuffix("/v1")

    # 1. Malformed JSON self-healing & exhaustion degradation
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            await client.post(f"{fake_base}/_qa/reset")
            with IsolatedBackendProcess(llm_base_url=fake_url) as backend:
                conv = (await client.post(f"{backend.base_url}/api/conversations", json={"title": "S1"})).json()
                cid = conv["id"]
                await _upload_and_wait_ready(client, backend.base_url, cid, "s1.md", "# 模块1\nTCP 慢启动与拥塞控制机制")

                # 1a: First agent2 call malformed, retry recovers
                await client.post(f"{fake_base}/_qa/config", json={"role_malformed_calls": {"agent2": [1]}})
                qs_recover = await _dispatch_via_chat(client, backend.base_url, cid, "[QA_DISPATCH:16]")
                body_rec = await _poll_quiz_until(client, backend.base_url, qs_recover, {"ready", "failed", "partial_failed"})
                assert body_rec["quiz_set"]["status"] == "ready", f"Expected recovery to ready, got {body_rec['quiz_set']}"
                assert len(body_rec["questions"]) == 16, f"Expected 16 questions, got {len(body_rec['questions'])}"

                # 1b: All agent2 calls malformed -> settles cleanly to failed/partial_failed
                await client.post(f"{fake_base}/_qa/reset")
                await client.post(
                    f"{fake_base}/_qa/config",
                    json={"role_malformed_calls": {"agent2": list(range(1, 20))}},
                )
                qs_fail = await _dispatch_via_chat(client, backend.base_url, cid, "[QA_DISPATCH:8]")
                body_fail = await _poll_quiz_until(client, backend.base_url, qs_fail, {"ready", "failed", "partial_failed"})
                assert body_fail["quiz_set"]["status"] in {"failed", "partial_failed"}, body_fail["quiz_set"]

        results.append(ScenarioResult("1. 格式破坏与单批自愈/降级", True, "单次截断自愈 ready；连续失败收敛为 failed/partial_failed", time.monotonic() - t0))
    except (AssertionError, httpx.HTTPError, OSError, ValueError, KeyError) as exc:
        _append_bug_report(
            title="格式破坏重试或失败降级异常",
            severity="P1",
            scenario="场景1 格式破坏测试",
            expected="单次截断 JSON 应重试恢复 ready；持续失败应收敛为 failed/partial_failed",
            actual=str(exc),
            evidence=traceback.format_exc(),
        )
        results.append(ScenarioResult("1. 格式破坏与单批自愈/降级", False, str(exc), time.monotonic() - t0))

    # 2. 429 rate-limit storm & retry-grade recovery
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            await client.post(f"{fake_base}/_qa/reset")
            with IsolatedBackendProcess(llm_base_url=fake_url) as backend:
                conv = (await client.post(f"{backend.base_url}/api/conversations", json={"title": "S2"})).json()
                cid = conv["id"]
                await _upload_and_wait_ready(client, backend.base_url, cid, "s2.md", "# 事务\nACID 与隔离级别")
                qs_id = await _dispatch_via_chat(client, backend.base_url, cid, "[QA_DISPATCH_MIXED:2]")
                qs_body = await _poll_quiz_until(client, backend.base_url, qs_id, {"ready"})
                sa_q = next(q for q in qs_body["questions"] if q["question_type"] == "short_answer")

                await client.post(
                    f"{fake_base}/_qa/config",
                    json={"role_rate_limit_calls": {"agent3": list(range(1, 15))}},
                )
                sub = await client.post(
                    f"{backend.base_url}/api/quiz-sets/{qs_id}/questions/{sa_q['id']}/submit",
                    json={"user_answer": "原子性、一致性、隔离性、持久性"},
                )
                assert sub.status_code == 200

                # Wait until GradingWorker exhausts retries and marks failed
                settled_status = ""
                for _ in range(120):
                    cur = (await client.get(f"{backend.base_url}/api/quiz-sets/{qs_id}")).json()
                    q_cur = next(q for q in cur["questions"] if q["id"] == sa_q["id"])
                    settled_status = q_cur["attempt"]["grading_status"]
                    if settled_status in {"graded", "failed"}:
                        break
                    await asyncio.sleep(0.25)
                assert settled_status == "failed", f"Expected failed after 429 storm, got {settled_status}"

                await client.post(f"{fake_base}/_qa/config", json={"role_rate_limit_calls": {"agent3": []}})
                retry = await client.post(
                    f"{backend.base_url}/api/quiz-sets/{qs_id}/questions/{sa_q['id']}/retry-grade"
                )
                assert retry.status_code == 200

                recovered_status = ""
                for _ in range(60):
                    cur = (await client.get(f"{backend.base_url}/api/quiz-sets/{qs_id}")).json()
                    q_cur = next(q for q in cur["questions"] if q["id"] == sa_q["id"])
                    recovered_status = q_cur["attempt"]["grading_status"]
                    if recovered_status == "graded":
                        break
                    await asyncio.sleep(0.2)
                assert recovered_status == "graded", f"Retry-grade did not recover: {recovered_status}"

        results.append(ScenarioResult("2. 429 限流风暴与手动重判", True, "429 耗尽后落入 failed，retry-grade 后恢复 graded", time.monotonic() - t0))
    except (AssertionError, httpx.HTTPError, OSError, ValueError, KeyError) as exc:
        _append_bug_report(
            title="429 限流退避或手动重判恢复异常",
            severity="P0",
            scenario="场景2 限流与超时注入",
            expected="429 耗尽重试后标为 failed；retry-grade 应成功恢复为 graded",
            actual=str(exc),
            evidence=traceback.format_exc(),
        )
        results.append(ScenarioResult("2. 429 限流风暴与手动重判", False, str(exc), time.monotonic() - t0))

    # 3. Hard kill mid-generation & resume without duplicate batches
    t0 = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="doc2drill_qa_kill_", ignore_cleanup_errors=True) as td:
            shared_db = Path(td) / "kill_resume.db"
            async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
                await client.post(f"{fake_base}/_qa/reset")
                b1 = IsolatedBackendProcess(llm_base_url=fake_url, db_path=shared_db)
                b1.log_path = Path(td) / "uvicorn_b1.log"
                b1.start()
                try:
                    conv = (await client.post(f"{b1.base_url}/api/conversations", json={"title": "S3"})).json()
                    cid = conv["id"]
                    await _upload_and_wait_ready(client, b1.base_url, cid, "s3.md", "# 并发\n互斥锁与信号量")
                    await client.post(f"{fake_base}/_qa/config", json={"role_delays": {"agent2": 0.45}})
                    qs_id = await _dispatch_via_chat(client, b1.base_url, cid, "[QA_DISPATCH:32]")

                    killed_mid_flight = False
                    for _ in range(80):
                        cur = (await client.get(f"{b1.base_url}/api/quiz-sets/{qs_id}")).json()["quiz_set"]
                        if cur["completed_batches"] >= 1 and cur["status"] == "generating":
                            b1.kill()
                            killed_mid_flight = True
                            break
                        await asyncio.sleep(0.1)
                    assert killed_mid_flight, "Could not catch generating state with >=1 completed batch before kill"
                finally:
                    b1.kill()

                await client.post(f"{fake_base}/_qa/reset")
                b2 = IsolatedBackendProcess(llm_base_url=fake_url, db_path=shared_db)
                b2.log_path = Path(td) / "uvicorn_b2.log"
                with b2:
                    pre_res = (await client.get(f"{b2.base_url}/api/quiz-sets/{qs_id}")).json()["quiz_set"]
                    assert pre_res["status"] == "partial_failed", f"Expected partial_failed after restart, got {pre_res}"
                    done_before_resume = int(pre_res["completed_batches"])

                    res_resume = await client.post(f"{b2.base_url}/api/quiz-sets/{qs_id}/resume")
                    assert res_resume.status_code == 200, res_resume.text

                    final_body = await _poll_quiz_until(client, b2.base_url, qs_id, {"ready"})
                    assert len(final_body["questions"]) == 32, f"Expected 32 questions, got {len(final_body['questions'])}"

                    reqs = (await client.get(f"{fake_base}/_qa/requests")).json()["requests"]
                    agent2_calls = [r for r in reqs if r["role"] == "agent2"]
                    assert len(agent2_calls) <= 4 - done_before_resume, (
                        f"Resumed re-ran completed batches! done_before={done_before_resume}, agent2_calls={len(agent2_calls)}"
                    )

        results.append(ScenarioResult("3. 真进程强杀与断点续传", True, "强杀重启恢复 partial_failed，续传仅跑剩余批次，总题数精确 32", time.monotonic() - t0))
    except (AssertionError, httpx.HTTPError, OSError, ValueError, KeyError) as exc:
        _append_bug_report(
            title="强杀进程后断点续传重复出题或题数不一致",
            severity="P0",
            scenario="场景3 真进程强杀与断点续传",
            expected="重启后标为 partial_failed，resume 仅补跑未完成批次且总题数严格 32",
            actual=str(exc),
            evidence=traceback.format_exc(),
        )
        results.append(ScenarioResult("3. 真进程强杀与断点续传", False, str(exc), time.monotonic() - t0))

    # 4 & 5. Concurrent 25-submission race + EWMA count + Prefix byte invariance
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            await client.post(f"{fake_base}/_qa/reset")
            with IsolatedBackendProcess(llm_base_url=fake_url) as backend:
                conv = (await client.post(f"{backend.base_url}/api/conversations", json={"title": "S4"})).json()
                cid = conv["id"]
                await _upload_and_wait_ready(client, backend.base_url, cid, "s4.md", "# 算法\n快速排序与动态规划")
                qs_id = await _dispatch_via_chat(client, backend.base_url, cid, "[QA_DISPATCH:25]")
                qs_body = await _poll_quiz_until(client, backend.base_url, qs_id, {"ready"})
                questions = qs_body["questions"]
                assert len(questions) == 25, f"Expected 25 questions, got {len(questions)}"

                # Prefix invariance check on all agent2 calls from the 25-question generation
                reqs = (await client.get(f"{fake_base}/_qa/requests")).json()["requests"]
                agent2_sys = [r["messages"][0]["content"] for r in reqs if r["role"] == "agent2"]
                assert len(agent2_sys) >= 3, f"Expected multi-batch agent2 calls, got {len(agent2_sys)}"
                assert len(set(agent2_sys)) == 1, "Prompt prefix invariance broken across agent2 batches!"

                # 25 concurrent answer submissions (mix correct & incorrect)
                async def _submit_one(idx: int, qid: str) -> int:
                    ans = "A" if idx % 2 == 0 else "B"
                    r = await client.post(
                        f"{backend.base_url}/api/quiz-sets/{qs_id}/questions/{qid}/submit",
                        json={"user_answer": ans},
                    )
                    return r.status_code

                statuses = await asyncio.gather(
                    *[_submit_one(i, q["id"]) for i, q in enumerate(questions)]
                )
                assert all(code == 200 for code in statuses), f"Non-200 in concurrent submit: {statuses}"

                # Wait for all 25 attempts to reach graded
                for _ in range(120):
                    cur = (await client.get(f"{backend.base_url}/api/quiz-sets/{qs_id}")).json()
                    if all(q["attempt"]["grading_status"] == "graded" for q in cur["questions"]):
                        break
                    await asyncio.sleep(0.2)
                else:
                    raise AssertionError("Not all 25 concurrent submissions reached graded")

                conn = sqlite3.connect(backend.db_path)
                row = conn.execute(
                    "SELECT attempt_count FROM knowledge_mastery WHERE conversation_id = ? AND target_type = 'module'",
                    (cid,),
                ).fetchone()
                conn.close()
                assert row is not None and int(row[0]) == 25, f"Expected attempt_count=25, got {row}"

        results.append(ScenarioResult("4&5. 25题并发交题竞态 + 前缀字节一致性", True, "25并发无锁表且 EWMA attempt_count=25；4批次前缀字节100%一致", time.monotonic() - t0))
    except (AssertionError, httpx.HTTPError, OSError, ValueError, KeyError) as exc:
        _append_bug_report(
            title="并发交题 EWMA 丢计数 / SQLite 锁表 / 前缀不一致",
            severity="P0",
            scenario="场景4&5 并发与前缀校验",
            expected="25并发全部graded且attempt_count=25；agent2 system_prompt 字节完全一致",
            actual=str(exc),
            evidence=traceback.format_exc(),
        )
        results.append(ScenarioResult("4&5. 25题并发交题竞态 + 前缀字节一致性", False, str(exc), time.monotonic() - t0))

    # 6. Delete document mid-quiz + stream abort resilience
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            await client.post(f"{fake_base}/_qa/reset")
            with IsolatedBackendProcess(llm_base_url=fake_url) as backend:
                conv = (await client.post(f"{backend.base_url}/api/conversations", json={"title": "S6"})).json()
                cid = conv["id"]
                doc_a_id = await _upload_and_wait_ready(client, backend.base_url, cid, "docA.md", "# 资料A\n内容A")
                await _upload_and_wait_ready(client, backend.base_url, cid, "docB.md", "# 资料B\n内容B")

                await client.post(f"{fake_base}/_qa/config", json={"role_delays": {"agent2": 0.3}})
                await _dispatch_via_chat(client, backend.base_url, cid, "[QA_DISPATCH:16]")
                del_res = await client.delete(f"{backend.base_url}/api/conversations/{cid}/documents/{doc_a_id}")
                assert del_res.status_code == 200, f"Delete mid-quiz failed: {del_res.status_code} {del_res.text}"

                prof = await client.get(f"{backend.base_url}/api/conversations/{cid}/weakness-profile")
                assert prof.status_code == 200

                # Stream abort resilience
                async with client.stream(
                    "POST",
                    f"{backend.base_url}/api/conversations/{cid}/chat/stream",
                    json={"message": "测试流式中断"},
                ) as s_resp:
                    assert s_resp.status_code == 200
                    async for _chunk in s_resp.aiter_bytes():
                        break  # Abort after first chunk

                follow = await client.post(
                    f"{backend.base_url}/api/conversations/{cid}/chat",
                    json={"message": "中断后恢复测试"},
                )
                assert follow.status_code == 200

        results.append(ScenarioResult("6. 删资料竞态与流式主动中断", True, "后台出题期删资料与流式 Abort 均无崩溃且后续恢复正常", time.monotonic() - t0))
    except (AssertionError, httpx.HTTPError, OSError, ValueError, KeyError) as exc:
        _append_bug_report(
            title="出题中删资料或流式中断导致状态异常",
            severity="P1",
            scenario="场景6 删资料与流式中断",
            expected="删资料返回200且画像正常；流式中断后同对话可继续正常交互",
            actual=str(exc),
            evidence=traceback.format_exc(),
        )
        results.append(ScenarioResult("6. 删资料竞态与流式主动中断", False, str(exc), time.monotonic() - t0))

    return results


def main() -> int:
    fake_port = find_free_port()
    fake_proc = subprocess.Popen(
        [
            resolve_backend_python(),
            "-m",
            "uvicorn",
            "qa.fake_openai_server:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(fake_port),
        ],
        cwd=str(ROOT_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    fake_url = f"http://127.0.0.1:{fake_port}/v1"
    try:
        with httpx.Client(timeout=2.0, trust_env=False) as client:
            for _ in range(40):
                try:
                    if client.get(f"http://127.0.0.1:{fake_port}/_qa/requests").status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.1)

        results = asyncio.run(run_all_scenarios(fake_url))
    finally:
        fake_proc.terminate()
        try:
            fake_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            fake_proc.kill()
            fake_proc.wait(timeout=5)

    print("\n=== Step 2 Chaos QA Summary ===")
    failed = 0
    for r in results:
        mark = "PASS" if r.passed else "FAIL"
        if not r.passed:
            failed += 1
        print(f"[{mark}] {r.name} ({r.elapsed_sec:.2f}s) -> {r.detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
