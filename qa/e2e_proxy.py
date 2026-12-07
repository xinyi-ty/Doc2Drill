"""Lightweight FastAPI reverse proxy for isolated Step 5 E2E testing."""

from __future__ import annotations

import os
import sys

import httpx
import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response, StreamingResponse


def create_app(backend_url: str, frontend_url: str) -> FastAPI:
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
        headers = {k: v for k, v in request.headers.items() if k.lower() not in skip_req_headers}
        body = await request.body()

        client = httpx.AsyncClient(trust_env=False, timeout=120.0)
        req = client.build_request(request.method, target, headers=headers, content=body)
        upstream = await client.send(req, stream=True)
        resp_headers = {k: v for k, v in upstream.headers.items() if k.lower() not in skip_resp_headers}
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
        return Response(content=raw, status_code=upstream.status_code, headers=resp_headers)

    @proxy_app.api_route(
        "/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    )
    async def _proxy_frontend(path: str, request: Request) -> Response:
        target = f"{frontend_url}/{path}"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        headers = {k: v for k, v in request.headers.items() if k.lower() not in skip_req_headers}
        body = await request.body()
        async with httpx.AsyncClient(trust_env=False, timeout=60.0) as client:
            upstream = await client.request(request.method, target, headers=headers, content=body)
        resp_headers = {k: v for k, v in upstream.headers.items() if k.lower() not in skip_resp_headers}
        return Response(content=upstream.content, status_code=upstream.status_code, headers=resp_headers)

    return proxy_app


if __name__ == "__main__":
    b_url = os.environ["QA_PROXY_BACKEND_URL"]
    f_url = os.environ["QA_PROXY_FRONTEND_URL"]
    port = int(os.environ["QA_PROXY_PORT"])
    uvicorn.run(create_app(b_url, f_url), host="127.0.0.1", port=port, log_level="warning")
