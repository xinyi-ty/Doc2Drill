"""DOC2Drill thin HTTP-forwarding MCP server for DeepSeek Harness (dsh)."""

import json
import os
import sys
from typing import Any

import httpx
from loguru import logger
from mcp.server.mcpserver import MCPServer

# Ensure stdio transport remains clean by routing all logs to stderr.
logger.remove()
logger.add(sys.stderr, level="INFO")

mcp = MCPServer("doc2drill")


def _get_api_base() -> str:
    """Return the DOC2Drill FastAPI base URL without trailing slash."""
    return os.environ.get("DOC2DRILL_API_BASE", "http://127.0.0.1:8000").rstrip("/")


async def _api_request(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Forward an HTTP request directly to local DOC2Drill FastAPI (bypassing proxies)."""
    base_url = _get_api_base()
    url = f"{base_url}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            resp = await client.request(
                method,
                url,
                json=json_body,
                params={k: v for k, v in (params or {}).items() if v is not None},
            )
            if resp.status_code >= 400:
                detail: Any
                try:
                    detail = resp.json()
                except ValueError:
                    detail = resp.text
                return {
                    "ok": False,
                    "status_code": resp.status_code,
                    "url": url,
                    "error": detail,
                }
            return {"ok": True, "data": resp.json()}
    except httpx.HTTPError as exc:
        logger.warning(f"DOC2Drill request failed at {method} {url}: {exc}")
        return {"ok": False, "url": url, "error": str(exc)}


@mcp.tool()
async def ping_doc2drill() -> dict[str, Any]:
    """Check whether the local DOC2Drill FastAPI backend is reachable and healthy."""
    res = await _api_request("GET", "/api/health", timeout=5.0)
    if not res["ok"]:
        return {"ok": False, "base_url": _get_api_base(), "error": res.get("error")}
    return {"ok": True, "base_url": _get_api_base(), "health": res["data"]}


@mcp.tool()
async def list_conversations() -> dict[str, Any]:
    """List existing DOC2Drill study conversations ordered by most recently updated."""
    return await _api_request("GET", "/api/conversations")


@mcp.tool()
async def create_conversation(title: str = "新对话") -> dict[str, Any]:
    """Create a new DOC2Drill study conversation workspace and return its id."""
    return await _api_request("POST", "/api/conversations", json_body={"title": title})


@mcp.tool()
async def get_conversation_workspace(conversation_id: str) -> dict[str, Any]:
    """Inspect a conversation's saved documents, knowledge_modules (with module_id), and quiz_sets."""
    return await _api_request("GET", f"/api/conversations/{conversation_id}")


@mcp.tool()
async def dispatch_quiz_generation(
    conversation_id: str,
    title: str,
    modules: list[dict[str, Any]] | None = None,
    allocations: list[dict[str, Any]] | None = None,
    style_notes: str = "",
    adaptive_mode: bool = False,
) -> dict[str, Any]:
    """Dispatch async batch quiz generation directly (bypassing Agent 1 planning).

    Provide EITHER `modules` (for first-time generation after reading files) OR
    `allocations` (to reuse existing `module_id`s from `get_conversation_workspace`):
    - For adaptive consolidation on weak areas, first call `get_review_and_weakness`,
      then reuse `module_id`s via `allocations` with `adaptive_mode=True`.
    - Each item in `modules`: {"title": str, "content": str, "summary": str (opt),
      "single_choice": int (0), "multiple_choice": int (0), "fill_blank": int (0),
      "short_answer": int (0), "focus": str (opt)}
    - Each item in `allocations`: {"module_id": str, "single_choice": int (0),
      "multiple_choice": int (0), "fill_blank": int (0), "short_answer": int (0),
      "focus": str (opt)}
    Returns `quiz_set_id`, `frontend_url`, and `card_fence` immediately while Agent 2 runs in background.
    Always include the returned `card_fence` verbatim in your reply so the native interactive quiz card renders in chat.
    """
    body: dict[str, Any] = {
        "title": title,
        "style_notes": style_notes,
        "adaptive_mode": adaptive_mode,
    }
    if modules is not None:
        body["modules"] = modules
    if allocations is not None:
        body["allocations"] = allocations
    res = await _api_request(
        "POST",
        f"/api/conversations/{conversation_id}/quiz-sets/dispatch",
        json_body=body,
        timeout=30.0,
    )
    if res.get("ok") and isinstance(res.get("data"), dict):
        data = res["data"]
        card_payload = json.dumps(
            {
                "quiz_set_id": data.get("quiz_set_id"),
                "conversation_id": data.get("conversation_id"),
                "title": data.get("title"),
            },
            ensure_ascii=False,
        )
        data["card_fence"] = f"```quizflow\n{card_payload}\n```"
    return res


@mcp.tool()
async def get_quiz_set_detail(
    quiz_set_id: str,
    include_questions: bool = False,
) -> dict[str, Any]:
    """Check quiz generation progress and attempt summary; set include_questions=True to fetch questions."""
    res = await _api_request("GET", f"/api/quiz-sets/{quiz_set_id}")
    if not res["ok"] or include_questions:
        return res

    detail = res["data"]
    questions = detail.get("questions", [])
    status_counts: dict[str, int] = {}
    for q in questions:
        gs = (q.get("attempt") or {}).get("grading_status") or "unanswered"
        status_counts[gs] = status_counts.get(gs, 0) + 1
    return {
        "ok": True,
        "data": {
            "quiz_set": detail.get("quiz_set"),
            "generated_question_count": len(questions),
            "grading_status_counts": status_counts,
        },
    }


@mcp.tool()
async def get_review_and_weakness(
    conversation_id: str,
    module_title: str | None = None,
    question_type: str | None = None,
) -> dict[str, Any]:
    """Fetch wrong/partial answers and EWMA weakness profile for follow-up tutoring or adaptive quizzing."""
    review_res = await _api_request(
        "GET",
        f"/api/conversations/{conversation_id}/review",
        params={"module_title": module_title, "question_type": question_type},
    )
    if not review_res["ok"]:
        return review_res
    weakness_res = await _api_request(
        "GET",
        f"/api/conversations/{conversation_id}/weakness-profile",
    )
    return {
        "ok": True,
        "data": {
            "review": review_res["data"],
            "weakness_profile": weakness_res.get("data") if weakness_res["ok"] else None,
        },
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")
