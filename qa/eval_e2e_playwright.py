"""Step 5: Isolated Playwright Full-Stack E2E UI Stress Test."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
from playwright.sync_api import expect, sync_playwright

QA_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = QA_DIR.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
ARTIFACTS_DIR = QA_DIR / "e2e_artifacts"
REPORT_PATH = QA_DIR / "e2e_report.json"

sys.path.insert(0, str(QA_DIR))
from harness import IsolatedBackendProcess, find_free_port, resolve_backend_python  # noqa: E402


def _kill_process_tree(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        proc.terminate()
    with suppress(Exception):
        proc.wait(timeout=5)


def _create_reverse_proxy_app(backend_url: str, frontend_url: str) -> FastAPI:
    proxy_app = FastAPI(title="QA E2E Reverse Proxy")
    skip_req_headers = {"host", "content-length", "connection"}
    skip_resp_headers = {"content-length", "transfer-encoding", "connection", "content-encoding"}

    @proxy_app.websocket("/_next/webpack-hmr")
    async def _hmr_noop(ws: WebSocket) -> None:
        await ws.accept()
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            return

    @proxy_app.api_route(
        "/api/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )
    async def _proxy_api(path: str, request: Request) -> Response:
        target = f"{backend_url}/api/{path}"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower() not in skip_req_headers
        }
        body = await request.body()

        client = httpx.AsyncClient(trust_env=False, timeout=120.0)
        req = client.build_request(
            request.method,
            target,
            headers=headers,
            content=body,
        )
        upstream = await client.send(req, stream=True)
        resp_headers = {
            k: v
            for k, v in upstream.headers.items()
            if k.lower() not in skip_resp_headers
        }
        content_type = upstream.headers.get("content-type", "")
        if "text/event-stream" in content_type.lower():
            async def _stream_bytes():
                try:
                    async for chunk in upstream.aiter_bytes():
                        yield chunk
                finally:
                    await upstream.aclose()
                    await client.aclose()

            return StreamingResponse(
                _stream_bytes(),
                status_code=upstream.status_code,
                headers=resp_headers,
                media_type="text/event-stream",
            )

        raw = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        return Response(
            content=raw,
            status_code=upstream.status_code,
            headers=resp_headers,
        )

    @proxy_app.api_route(
        "/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    )
    async def _proxy_frontend(path: str, request: Request) -> Response:
        target = f"{frontend_url}/{path}"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower() not in skip_req_headers
        }
        body = await request.body()
        async with httpx.AsyncClient(trust_env=False, timeout=60.0) as client:
            upstream = await client.request(
                request.method,
                target,
                headers=headers,
                content=body,
            )
        resp_headers = {
            k: v
            for k, v in upstream.headers.items()
            if k.lower() not in skip_resp_headers
        }
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers=resp_headers,
        )

    return proxy_app


def _wait_http_ok(url: str, timeout_sec: float = 45.0, proc: subprocess.Popen[Any] | None = None) -> None:
    deadline = time.monotonic() + timeout_sec
    with httpx.Client(timeout=2.0, trust_env=False) as client:
        while time.monotonic() < deadline:
            if proc is not None and proc.poll() is not None:
                raise RuntimeError(f"Process exited prematurely with code {proc.returncode} while waiting for {url}")
            with suppress(httpx.HTTPError):
                resp = client.get(url)
                if resp.status_code < 500:
                    return
            time.sleep(0.3)
    raise TimeoutError(f"Service did not become ready within {timeout_sec}s: {url}")


def _write_temp_notes(temp_dir: Path) -> Path:
    notes_path = temp_dir / "qa_e2e_notes.md"
    notes_path.write_text(
        "# 计算机网络与系统核心笔记\n\n"
        "## 一、TCP 拥塞控制\n"
        "1. **慢启动**：初始拥塞窗口 cwnd 从 1 MSS 开始，每收到一个 ACK 窗口翻倍，呈指数增长直到达到慢启动门限 ssthresh。\n"
        "2. **拥塞避免**：超过 ssthresh 后每经过一个 RTT，cwnd 线性加 1 MSS。\n"
        "3. **快重传与快恢复**：收到 3 个冗余 ACK 立即重传丢失报文段，并将 ssthresh 设为当前 cwnd 的一半。\n\n"
        "## 二、Transformer 与注意力机制\n"
        "1. **Scaled Dot-Product Attention**：通过除以 sqrt(d_k) 防止点积过大导致 Softmax 梯度消失。\n"
        "2. **LayerNorm**：在特征维度做归一化，不依赖 Batch Size，适合变长序列与 Batch=1 推理。\n",
        encoding="utf-8",
    )
    return notes_path


def run_e2e() -> dict[str, Any]:
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix="doc2drill_e2e_"))
    notes_path = _write_temp_notes(temp_dir)

    fake_port = find_free_port()
    frontend_port = find_free_port()
    proxy_port = find_free_port()
    fake_url = f"http://127.0.0.1:{fake_port}"
    frontend_url = f"http://127.0.0.1:{frontend_port}"
    proxy_url = f"http://127.0.0.1:{proxy_port}"

    fake_log_fh = (ARTIFACTS_DIR / "fake_openai.log").open("w", encoding="utf-8", errors="replace")
    next_log_fh = (ARTIFACTS_DIR / "next_dev.log").open("w", encoding="utf-8", errors="replace")
    proxy_log_fh = (ARTIFACTS_DIR / "proxy.log").open("w", encoding="utf-8", errors="replace")
    fake_proc: subprocess.Popen[str] | None = None
    next_proc: subprocess.Popen[str] | None = None
    proxy_proc: subprocess.Popen[str] | None = None
    backend: IsolatedBackendProcess | None = None

    events: list[dict[str, Any]] = []
    report: dict[str, Any] = {
        "status": "RUNNING",
        "scenarios": {},
        "switch_latencies_ms": [],
        "telemetry": {},
    }

    try:
        # 1. Start Fake OpenAI Server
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
            cwd=str(PROJECT_ROOT),
            stdout=fake_log_fh,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        _wait_http_ok(f"{fake_url}/_qa/requests", timeout_sec=15.0, proc=fake_proc)

        # 2. Start Isolated Backend Process
        backend = IsolatedBackendProcess(
            llm_base_url=f"{fake_url}/v1",
            llm_api_key="qa-fake-key",
            llm_model="qa-mock-model",
        )
        backend.start(timeout_sec=20.0)

        # 3. Start Next.js Dev Server on isolated port
        npx_cmd = "npx.cmd" if os.name == "nt" else "npx"
        next_env = os.environ.copy()
        next_env["DOC2DRILL_BACKEND_URL"] = backend.base_url
        next_proc = subprocess.Popen(
            [npx_cmd, "next", "dev", "-p", str(frontend_port)],
            cwd=str(FRONTEND_DIR),
            env=next_env,
            stdout=next_log_fh,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        _wait_http_ok(frontend_url, timeout_sec=45.0, proc=next_proc)

        # 4. Start Reverse Proxy Process (using backend venv Python)
        proxy_env = os.environ.copy()
        proxy_env["QA_PROXY_BACKEND_URL"] = backend.base_url
        proxy_env["QA_PROXY_FRONTEND_URL"] = frontend_url
        proxy_env["QA_PROXY_PORT"] = str(proxy_port)
        proxy_proc = subprocess.Popen(
            [resolve_backend_python(), str(QA_DIR / "e2e_proxy.py")],
            cwd=str(PROJECT_ROOT),
            env=proxy_env,
            stdout=proxy_log_fh,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        _wait_http_ok(f"{proxy_url}/api/health", timeout_sec=15.0, proc=proxy_proc)

        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            context.set_default_timeout(12000)
            page = context.new_page()

            page.on(
                "console",
                lambda msg: events.append({"kind": "console", "type": msg.type, "text": msg.text}),
            )
            page.on(
                "pageerror",
                lambda err: events.append({"kind": "pageerror", "text": str(err)}),
            )
            page.on(
                "requestfailed",
                lambda req: events.append(
                    {"kind": "requestfailed", "url": req.url, "method": req.method, "reason": req.failure}
                ),
            )
            page.on(
                "response",
                lambda resp: events.append(
                    {"kind": "http_5xx", "url": resp.url, "status": resp.status}
                )
                if resp.status >= 500
                else None,
            )

            try:
                resp = page.goto(proxy_url, wait_until="load", timeout=45000)
                if resp is None or not resp.ok:
                    raise AssertionError(f"首页返回非成功响应: {resp.status if resp else None}")

                # Wait for initial hydration (upload button visible & enabled)
                upload_btn = page.get_by_role("button", name="上传学习资料")
                expect(upload_btn).to_be_visible(timeout=20000)
                expect(upload_btn).to_be_enabled(timeout=20000)
                page.wait_for_timeout(300)

                # --- Scenario 1: Upload + Planning + Toggle + Dispatch 10 + Panel 3-State ---
                with page.expect_file_chooser(timeout=15000) as fc_info:
                    upload_btn.click()
                fc_info.value.set_files(str(notes_path))

                # Wait for planning_status == ready via backend API, then check UI
                with httpx.Client(trust_env=False, timeout=5.0) as client:
                    deadline = time.monotonic() + 25.0
                    conv_id = None
                    while time.monotonic() < deadline:
                        r = client.get(f"{backend.base_url}/api/conversations")
                        convs = r.json()
                        if convs and convs[0].get("planning_status") == "ready":
                            conv_id = convs[0]["id"]
                            break
                        time.sleep(0.3)
                    if not conv_id:
                        raise AssertionError("上传纯 Markdown 后模块规划未在 25s 内就绪")

                # Open 资料与模块 briefly to verify UI rendered planned module, then close or switch
                docs_btn = page.get_by_role("button", name="资料与模块")
                expect(docs_btn).to_be_visible()
                docs_btn.click()
                panel = page.get_by_label("右侧工作区面板")
                expect(panel).to_be_visible()
                expect(panel.get_by_text("QA核心模块").first).to_be_visible(timeout=10000)

                # Toggle 薄弱点出题 twice cleanly
                weakness_btn = page.get_by_role("switch", name="薄弱点出题")
                expect(weakness_btn).to_be_visible()
                weakness_btn.click()
                weakness_btn.click()

                # Dispatch 10 questions
                chat_input = page.locator("textarea").first
                chat_input.fill("[QA_DISPATCH:10]")
                page.get_by_role("button", name="发送消息").click()

                quiz_card_10 = page.get_by_text("共 10 题 · 点击在右侧展开刷题").first
                expect(quiz_card_10).to_be_visible(timeout=35000)
                quiz_card_10.click()

                expect(panel).to_be_visible()
                split_box = panel.bounding_box()
                if not split_box:
                    raise AssertionError("无法获取右侧面板分栏尺寸")

                page.get_by_role("button", name="占满全屏").click()
                page.wait_for_timeout(150)
                full_box = panel.bounding_box()
                if not full_box or full_box["width"] <= split_box["width"] * 1.25:
                    raise AssertionError(
                        f"占满全屏宽度未显著增大: split={split_box['width']}, full={full_box['width'] if full_box else None}"
                    )

                page.get_by_role("button", name="恢复分栏").click()
                page.wait_for_timeout(150)
                restored_box = panel.bounding_box()
                if not restored_box or abs(restored_box["width"] - split_box["width"]) > 40:
                    raise AssertionError(
                        f"恢复分栏宽度异常: split={split_box['width']}, restored={restored_box['width'] if restored_box else None}"
                    )

                page.get_by_role("button", name="收起右侧面板").click()
                expect(panel).to_be_hidden()
                quiz_card_10.click()
                expect(panel).to_be_visible()
                page.screenshot(path=str(ARTIFACTS_DIR / "01_panel_open.png"), full_page=True)

                report["scenarios"]["scenario_1_core_and_panel_toggle"] = {
                    "passed": True,
                    "split_width": round(split_box["width"], 1),
                    "fullscreen_width": round(full_box["width"], 1),
                    "restored_width": round(restored_box["width"], 1),
                }

                # --- Scenario 2: Rapid 10-question submission (<100ms hard assertion) ---
                with httpx.Client(trust_env=False, timeout=5.0) as client:
                    client.post(f"{fake_url}/_qa/config", json={"role_delays": {"agent3": 1.0}})

                switch_latencies: list[float] = []
                last_submit_ui_ms = 0.0
                for i in range(10):
                    expect(panel.get_by_text(f"第 {i + 1} / 10 题")).to_be_visible(timeout=5000)
                    opt_b = panel.locator("button", has_text="选项二").first
                    opt_b.click()

                    btn_name = "提交并下一题" if i < 9 else "提交作答"
                    submit_btn = panel.get_by_role("button", name=btn_name)
                    t0 = time.perf_counter()
                    submit_btn.click()
                    if i < 9:
                        expect(panel.get_by_text(f"第 {i + 2} / 10 题")).to_be_visible(timeout=5000)
                        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                        switch_latencies.append(dt_ms)
                    else:
                        expect(
                            panel.get_by_text("Agent 3 正在后台异步").or_(panel.get_by_text("回答错误")).first
                        ).to_be_visible(timeout=5000)
                        last_submit_ui_ms = round((time.perf_counter() - t0) * 1000.0, 2)

                report["switch_latencies_ms"] = switch_latencies
                report["last_submit_ui_ms"] = last_submit_ui_ms
                max_lat = max(switch_latencies)
                over_100 = [x for x in switch_latencies if x >= 100.0]

                # Wait without reload for background Agent 3 async grading/explanation to finish silently on Q10
                expect(panel.get_by_text("回答错误").first).to_be_visible(timeout=10000)
                expect(panel.get_by_text("Agent 3 正在后台异步")).to_be_hidden(timeout=35000)
                expect(panel.get_by_text("得分：").first).to_be_visible(timeout=5000)
                page.screenshot(path=str(ARTIFACTS_DIR / "02_graded_silent.png"), full_page=True)

                report["scenarios"]["scenario_2_rapid_submit_and_silent_grade"] = {
                    "passed": len(over_100) == 0,
                    "max_switch_latency_ms": max_lat,
                    "last_submit_ui_ms": last_submit_ui_ms,
                    "over_100ms_count": len(over_100),
                    "silent_ui_updated": True,
                }
                if over_100:
                    raise AssertionError(f"切题耗时超出 <100ms 硬指标: {switch_latencies}")

                # --- Scenario 3A: Mid-grading page.reload() lossless recovery ---
                with httpx.Client(trust_env=False, timeout=5.0) as client:
                    client.post(f"{fake_url}/_qa/config", json={"role_delays": {"agent3": 2.0}})

                chat_input = page.locator("textarea").first
                chat_input.fill("[QA_DISPATCH:6]")
                page.get_by_role("button", name="发送消息").click()

                quiz_card_6 = page.get_by_text("共 6 题 · 点击在右侧展开刷题").first
                expect(quiz_card_6).to_be_visible(timeout=35000)
                quiz_card_6.click()

                for i in range(4):
                    expect(panel.get_by_text(f"第 {i + 1} / 6 题")).to_be_visible(timeout=5000)
                    panel.locator("button", has_text="选项二").first.click()
                    panel.get_by_role("button", name="提交并下一题").click()

                page.reload(wait_until="load")
                expect(page.get_by_text("共 6 题 · 点击在右侧展开刷题").first).to_be_visible(timeout=20000)
                expect(page.get_by_text("共 10 题 · 点击在右侧展开刷题").first).to_be_visible(timeout=10000)

                page.get_by_text("共 6 题 · 点击在右侧展开刷题").first.click()
                expect(panel).to_be_visible()
                # Check Q1..Q4 preserved and graded
                for q_num in range(1, 5):
                    # Click question number grid or navigate to Q1..Q4
                    if q_num == 1:
                        while not panel.get_by_text("第 1 / 6 题").is_visible():
                            panel.get_by_role("button", name="上一题", exact=True).click()
                    else:
                        panel.get_by_role("button", name="下一题", exact=True).click()
                    expect(panel.get_by_text(f"第 {q_num} / 6 题")).to_be_visible()
                    expect(panel.get_by_text("回答错误").first).to_be_visible(timeout=25000)
                    expect(panel.get_by_text("得分：0 分").first).to_be_visible(timeout=5000)
                    expect(panel.get_by_text("Agent 3 正在后台异步")).to_be_hidden(timeout=25000)

                page.screenshot(path=str(ARTIFACTS_DIR / "03_after_reload.png"), full_page=True)
                report["scenarios"]["scenario_3a_reload_recovery"] = {"passed": True}

                # --- Scenario 3B: Mid-stream Stop Generation ---
                with httpx.Client(trust_env=False, timeout=5.0) as client:
                    client.post(
                        f"{fake_url}/_qa/config",
                        json={"role_delays": {}, "stream_chunk_delay_sec": 0.15},
                    )

                chat_input = page.locator("textarea").first
                chat_input.fill("请详细解释一下核心原理与边界条件")
                page.get_by_role("button", name="发送消息").click()

                stop_btn = page.get_by_role("button", name="停止生成")
                expect(stop_btn).to_be_visible(timeout=10000)
                page.wait_for_timeout(350)
                stop_btn.click()
                expect(page.get_by_role("button", name="发送消息")).to_be_visible(timeout=5000)

                with httpx.Client(trust_env=False, timeout=5.0) as client:
                    client.post(
                        f"{fake_url}/_qa/config",
                        json={"role_delays": {}, "stream_chunk_delay_sec": 0.01},
                    )
                report["scenarios"]["scenario_3b_stop_streaming"] = {"passed": True}

                # --- Scenario 4: Hover Anti-Jitter + Context Indicator + Narrow Viewport ---
                sidebar = page.get_by_label("对话历史侧栏")
                row_title = sidebar.locator("span.truncate").first
                expect(row_title).to_be_visible()
                before_box = row_title.bounding_box()
                row_title.hover()
                page.wait_for_timeout(150)
                after_box = row_title.bounding_box()
                if not before_box or not after_box:
                    raise AssertionError("无法测量侧栏标题 boundingBox")
                width_diff = abs(after_box["width"] - before_box["width"])
                height_diff = abs(after_box["height"] - before_box["height"])
                if width_diff > 1.0 or height_diff > 1.0:
                    raise AssertionError(
                        f"侧栏悬停出现宽度或高度抖动: before={before_box}, after={after_box}"
                    )
                pad_right = row_title.evaluate(
                    "el => parseFloat(getComputedStyle(el).paddingRight || '0')"
                )
                if pad_right < 48:
                    raise AssertionError(f"侧栏标题右侧未预留足够安全内边距: paddingRight={pad_right}")

                # Verify SettingsDialog consolidation limit plain input (10~100, no spin buttons)
                page.get_by_role("button", name="API 设置").click()
                limit_input = page.get_by_label("一键巩固题目上限")
                expect(limit_input).to_be_visible()
                assert limit_input.get_attribute("type") == "text"
                limit_input.fill("5")
                limit_input.press("Enter")
                expect(limit_input).to_have_value("10")
                limit_input.fill("200")
                limit_input.press("Enter")
                expect(limit_input).to_have_value("100")
                limit_input.fill("35")
                limit_input.press("Enter")
                expect(limit_input).to_have_value("35")
                page.get_by_role("button", name="关闭", exact=True).last.click()
                expect(limit_input).to_be_hidden()

                ctx_indicator = page.locator('[aria-label^="对话上下文占用"]').first
                expect(ctx_indicator).to_be_visible()

                page.set_viewport_size({"width": 1024, "height": 768})
                page.wait_for_timeout(150)
                expect(page.get_by_role("button", name="发送消息")).to_be_visible()
                page.screenshot(path=str(ARTIFACTS_DIR / "04_narrow_1024.png"), full_page=True)

                report["scenarios"]["scenario_4_hover_and_viewport"] = {
                    "passed": True,
                    "hover_width_diff": round(width_diff, 2),
                    "hover_height_diff": round(height_diff, 2),
                }
                report["status"] = "PASS"
            except Exception as exc:
                report["status"] = "FAIL"
                report["error"] = str(exc)
                with suppress(Exception):
                    page.screenshot(path=str(ARTIFACTS_DIR / "failure.png"), full_page=True)
                raise
            finally:
                console_errors = [e for e in events if e["kind"] == "console" and e["type"] == "error"]
                page_errors = [e for e in events if e["kind"] == "pageerror"]
                http_5xx = [e for e in events if e["kind"] == "http_5xx"]
                report["telemetry"] = {
                    "total_events": len(events),
                    "console_errors": len(console_errors),
                    "page_errors": len(page_errors),
                    "http_5xx": len(http_5xx),
                }
                (ARTIFACTS_DIR / "browser-events.json").write_text(
                    json.dumps(events, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                context.close()
                browser.close()
                if console_errors or page_errors or http_5xx:
                    report["status"] = "FAIL"
                    if "error" not in report:
                        report["error"] = (
                            f"零异常底线未通过: console_errors={len(console_errors)}, "
                            f"page_errors={len(page_errors)}, http_5xx={len(http_5xx)}"
                        )
    finally:
        REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        _kill_process_tree(proxy_proc)
        _kill_process_tree(next_proc)
        _kill_process_tree(fake_proc)
        if backend is not None:
            backend.cleanup()
        with suppress(Exception):
            fake_log_fh.close()
            next_log_fh.close()
            proxy_log_fh.close()
        import shutil

        shutil.rmtree(temp_dir, ignore_errors=True)

    return report


if __name__ == "__main__":
    res = run_e2e()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if res["status"] != "PASS":
        sys.exit(1)
