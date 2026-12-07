"""Zero-intrusion transparent HTTP proxy that logs real LLM traces to qa/traces.jsonl."""

from __future__ import annotations

import json
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse

QA_DIR = Path(__file__).resolve().parent
DEFAULT_TRACE_PATH = QA_DIR / "traces.jsonl"

app = FastAPI(title="DOC2Drill QA Trace Proxy")


def _resolve_upstream_base() -> str:
    base = os.environ.get("QA_UPSTREAM_LLM_BASE_URL", "").strip()
    if base:
        return base.rstrip("/")
    env_file = QA_DIR.parent / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip().startswith("LLM_BASE_URL="):
                return line.split("=", 1)[1].strip().strip('"').strip("'").rstrip("/")
    return "https://api.openai.com/v1"


def _detect_role(messages: list[dict[str, Any]]) -> str:
    sys_text = "\n".join(
        str(m.get("content") or "") for m in messages if m.get("role") == "system"
    )
    if "出题专家" in sys_text or "Agent 2" in sys_text:
        return "agent2"
    if "质检" in sys_text or "审校" in sys_text:
        return "reviewer"
    if "批改" in sys_text or "Agent 3" in sys_text:
        return "agent3"
    if "命题风格分析专家" in sys_text:
        return "reference_profiler"
    if "知识模块规划" in sys_text or "片段摘要" in sys_text or "文档知识提炼助手" in sys_text or "主控规划器" in sys_text:
        return "agent1_planner"
    if "Agent 1" in sys_text:
        return "agent1_chat"
    return "unknown"


def _append_trace(record: dict[str, Any]) -> None:
    trace_path = Path(os.environ.get("QA_TRACE_LOG_PATH", str(DEFAULT_TRACE_PATH)))
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    with trace_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


@app.api_route("/v1/{subpath:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy_v1(subpath: str, request: Request) -> Response:
    """Forward OpenAI-compatible requests to upstream while capturing full traces."""
    upstream_url = f"{_resolve_upstream_base()}/{subpath}"
    raw_body = await request.body()
    headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in {"host", "content-length"}
    }

    parsed_req: dict[str, Any] = {}
    if raw_body:
        try:
            parsed_req = json.loads(raw_body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            parsed_req = {}

    is_stream = bool(parsed_req.get("stream"))
    t0 = time.monotonic()

    if not is_stream:
        async with httpx.AsyncClient(timeout=180.0) as client:
            upstream_resp = await client.request(
                method=request.method,
                url=upstream_url,
                headers=headers,
                content=raw_body,
                params=request.query_params,
            )
        latency_ms = int((time.monotonic() - t0) * 1000)
        if subpath == "chat/completions":
            try:
                resp_json = upstream_resp.json()
            except (json.JSONDecodeError, ValueError):
                resp_json = {"raw_text": upstream_resp.text}
            _append_trace(
                {
                    "timestamp": time.time(),
                    "role": _detect_role(parsed_req.get("messages") or []),
                    "model": parsed_req.get("model"),
                    "stream": False,
                    "status_code": upstream_resp.status_code,
                    "latency_ms": latency_ms,
                    "messages": parsed_req.get("messages") or [],
                    "response": resp_json,
                }
            )
        return Response(
            content=upstream_resp.content,
            status_code=upstream_resp.status_code,
            media_type=upstream_resp.headers.get("content-type"),
        )

    client = httpx.AsyncClient(timeout=180.0)
    req = client.build_request(
        method=request.method,
        url=upstream_url,
        headers=headers,
        content=raw_body,
        params=request.query_params,
    )
    upstream_resp = await client.send(req, stream=True)

    async def _stream_forward() -> AsyncIterator[bytes]:
        collected_chunks: list[str] = []
        usage_obj: Any = None
        try:
            async for chunk in upstream_resp.aiter_raw():
                collected_chunks.append(chunk.decode("utf-8", errors="replace"))
                yield chunk
        finally:
            await upstream_resp.aclose()
            await client.aclose()
            latency_ms = int((time.monotonic() - t0) * 1000)
            full_raw = "".join(collected_chunks)
            assembled_text = []
            for line in full_raw.splitlines():
                if line.startswith("data:") and not line.strip().endswith("[DONE]"):
                    try:
                        frame = json.loads(line[5:].strip())
                        if frame.get("usage"):
                            usage_obj = frame["usage"]
                        choices = frame.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            if delta.get("content"):
                                assembled_text.append(str(delta["content"]))
                    except (json.JSONDecodeError, KeyError, TypeError):
                        continue
            _append_trace(
                {
                    "timestamp": time.time(),
                    "role": _detect_role(parsed_req.get("messages") or []),
                    "model": parsed_req.get("model"),
                    "stream": True,
                    "status_code": upstream_resp.status_code,
                    "latency_ms": latency_ms,
                    "messages": parsed_req.get("messages") or [],
                    "assembled_text": "".join(assembled_text),
                    "usage": usage_obj,
                }
            )

    return StreamingResponse(
        _stream_forward(),
        status_code=upstream_resp.status_code,
        media_type=upstream_resp.headers.get("content-type", "text/event-stream"),
    )


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=18082)
