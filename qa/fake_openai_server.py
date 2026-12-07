"""Local Fake OpenAI-Compatible Server for zero-cost chaos & prefix-cache QA."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="DOC2Drill QA Fake OpenAI Server")


class FakeServerState:
    """In-memory request recorder and per-role fault-injection controller."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.call_count = 0
        self.role_counts: dict[str, int] = defaultdict(int)
        self.requests: list[dict[str, Any]] = []
        self.delay_sec: float = 0.0
        self.stream_chunk_delay_sec: float = 0.01
        self.role_delays: dict[str, float] = {}
        self.rate_limit_calls: set[int] = set()
        self.malformed_json_calls: set[int] = set()
        self.fail_calls: set[int] = set()
        self.role_rate_limit_calls: dict[str, set[int]] = {}
        self.role_malformed_calls: dict[str, set[int]] = {}
        self.role_fail_calls: dict[str, set[int]] = {}


STATE = FakeServerState()


def _detect_role(messages: list[dict[str, Any]], has_tools: bool) -> str:
    sys_text = ""
    user_text = ""
    for msg in messages:
        role = str(msg.get("role") or "")
        content = msg.get("content")
        text = (
            content
            if isinstance(content, str)
            else json.dumps(content, ensure_ascii=False)
        )
        if role == "system":
            sys_text += "\n" + text
        elif role == "user":
            user_text += "\n" + text

    if "出题专家" in sys_text or "Agent 2" in sys_text:
        return "agent2"
    if "质检" in sys_text or "审校" in sys_text or "revision" in sys_text.lower():
        return "reviewer"
    if "批改" in sys_text or "Agent 3" in sys_text:
        return "agent3"
    if "文档知识提炼助手" in sys_text:
        return "chunk_summary"
    if (
        "主控规划器" in sys_text
        or "知识模块规划" in sys_text
        or "ModulePlan" in sys_text
        or "module_plan" in sys_text.lower()
    ):
        return "planner"
    if "上下文压缩" in sys_text or "早期对话摘要" in user_text:
        return "compactor"
    if "Agent 1" in sys_text or has_tools:
        return "agent1"
    return "default"


_QA_TOPICS = [
    "二叉树遍历", "红黑树旋转", "哈希冲突", "快速排序分区", "堆排序建堆",
    "动态规划转移", "迪杰斯特拉最短路", "拓扑排序入度", "B+树索引", "MVCC版本链",
    "TCP慢启动", "快重传门限", "HTTP缓存控制", "TLS握手", "DNS递归查询",
    "进程上下文切换", "页表TLB命中", "死锁银行家算法", "信号量PV操作", "虚拟内存缺页",
    "Raft领导选举", "Paxos多数派", "CAP权衡", "布隆过滤器", "一致性哈希",
    "卷积核步长", "反向传播梯度", "注意力机制", "批量归一化", "残差连接",
    "梯度裁剪", "余弦退火", "交叉熵损失", "正则化权重", "随机森林采样",
]


_STEM_TEMPLATES = [
    "在{topic}的设计中，最核心的约束条件是什么（{uid}）？",
    "针对{topic}场景，下列哪项优化策略最有效（{uid}）？",
    "分析{topic}时，通常需要优先权衡哪个指标（{uid}）？",
    "关于{topic}的运行边界，下列判断正确的是（{uid}）？",
    "若{topic}发生高并发竞争，推荐采用哪种方案（{uid}）？",
    "对比传统实现，{topic}机制引入了什么关键改进（{uid}）？",
]


def _distinct_phrase(call_idx: int, q_idx: int) -> tuple[str, str]:
    idx = call_idx * 17 + q_idx
    topic = _QA_TOPICS[idx % len(_QA_TOPICS)]
    uid = uuid.uuid4().hex[:10]
    tpl = _STEM_TEMPLATES[idx % len(_STEM_TEMPLATES)]
    return topic, tpl.format(topic=topic, uid=uid)


def _build_agent2_payload(user_text: str, call_idx: int) -> str:
    def _extract_count(label: str) -> int:
        m = re.search(rf"{label}\s*(\d+)\s*题", user_text)
        return int(m.group(1)) if m else 0

    sc = _extract_count("单选题")
    mc = _extract_count("多选题")
    fb = _extract_count("填空题")
    sa = _extract_count("简答题")
    if sc + mc + fb + sa == 0:
        sc = 1

    chunk_labels = re.findall(r"\[(C\d+)\]", user_text) or ["C1"]
    primary_label = chunk_labels[0]

    questions: list[dict[str, Any]] = []
    q_idx = 0
    for _ in range(sc):
        q_idx += 1
        _topic, stem_text = _distinct_phrase(call_idx, q_idx)
        questions.append(
            {
                "question_type": "single_choice",
                "stem": stem_text,
                "options": ["A. 选项一", "B. 选项二", "C. 选项三", "D. 选项四"],
                "correct_answer": "A",
                "answer_hint": "参考原文核心概念即可判定",
                "source_chunk_ids": [primary_label],
            }
        )
    for _ in range(mc):
        q_idx += 1
        phrase, _ = _distinct_phrase(call_idx, q_idx)
        questions.append(
            {
                "question_type": "multiple_choice",
                "stem": f"针对{phrase}（{uuid.uuid4().hex[:8]}）的实现机制，以下说法正确的有？",
                "options": ["A. 选项一", "B. 选项二", "C. 选项三", "D. 选项四"],
                "correct_answer": ["A", "B"],
                "answer_hint": "同时包含两项核心要素",
                "source_chunk_ids": [primary_label],
            }
        )
    for _ in range(fb):
        q_idx += 1
        phrase, _ = _distinct_phrase(call_idx, q_idx)
        questions.append(
            {
                "question_type": "fill_blank",
                "stem": f"在{phrase}（{uuid.uuid4().hex[:8]}）中，用于控制关键流程的核心参数是 ____ 。",
                "options": None,
                "correct_answer": "慢启动",
                "answer_hint": "标准术语为慢启动",
                "source_chunk_ids": [primary_label],
            }
        )
    for _ in range(sa):
        q_idx += 1
        phrase, _ = _distinct_phrase(call_idx, q_idx)
        questions.append(
            {
                "question_type": "short_answer",
                "stem": f"请简述{phrase}（{uuid.uuid4().hex[:8]}）的工作原理及其适用边界条件。",
                "options": None,
                "correct_answer": "阐述核心机制与边界条件",
                "answer_hint": "需涵盖机制原理与适用前提",
                "rubric_points": [
                    {"point": "说明核心机制", "weight": 60},
                    {"point": "指出适用条件", "weight": 40},
                ],
                "source_chunk_ids": [primary_label],
            }
        )
    return json.dumps({"questions": questions}, ensure_ascii=False)


def _maybe_build_agent1_tool_call(messages: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """When user message includes [QA_DISPATCH:N] or [QA_DISPATCH_MIXED:N], emit dispatch_quiz_generation."""
    if not messages or messages[-1].get("role") == "tool":
        return None
    last_user = ""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            c = msg.get("content")
            last_user = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
            break
    m_single = re.search(r"\[QA_DISPATCH:(\d+)\]", last_user)
    m_mixed = re.search(r"\[QA_DISPATCH_MIXED:(\d+)\]", last_user)
    if not m_single and not m_mixed:
        return None

    sys_text = "\n".join(
        str(m.get("content") or "") for m in messages if m.get("role") == "system"
    )
    mod_matches = re.findall(r"模块 ID:\s*([^\s|]+)\s*\|\s*标题:\s*([^\s|]+)", sys_text)
    if not mod_matches:
        return None
    mod_id, mod_title = mod_matches[0]

    if m_mixed:
        total = int(m_mixed.group(1))
        sc = max(1, total // 2)
        sa = max(0, total - sc)
        alloc = {
            "module_id": mod_id,
            "module_title": mod_title,
            "single_choice": sc,
            "multiple_choice": 0,
            "fill_blank": 0,
            "short_answer": sa,
            "focus": "QA 混沌混编出题",
        }
    else:
        assert m_single is not None
        total = int(m_single.group(1))
        alloc = {
            "module_id": mod_id,
            "module_title": mod_title,
            "single_choice": total,
            "multiple_choice": 0,
            "fill_blank": 0,
            "short_answer": 0,
            "focus": "QA 混沌测试",
        }

    args_obj = {
        "title": f"QA混沌题集({total}题)",
        "style_notes": "QA测试",
        "adaptive_mode": True,
        "use_recommended_quota": False,
        "allocations": [alloc],
    }
    return [
        {
            "id": f"call_qa_{uuid.uuid4().hex[:8]}",
            "type": "function",
            "function": {
                "name": "dispatch_quiz_generation",
                "arguments": json.dumps(args_obj, ensure_ascii=False),
            },
        }
    ]


def _build_role_content(role: str, messages: list[dict[str, Any]], call_idx: int) -> str:
    user_text = "\n".join(
        str(m.get("content") or "") for m in messages if m.get("role") == "user"
    )
    if role == "agent2":
        return _build_agent2_payload(user_text, call_idx)
    if role == "reviewer":
        count = max(1, len(re.findall(r'"stem"\s*:', user_text)))
        items = [
            {"index": i, "passed": True, "rejection_reason": ""}
            for i in range(count)
        ]
        return json.dumps({"items": items}, ensure_ascii=False)
    if role == "agent3":
        return json.dumps(
            {
                "verdict": "correct",
                "score": 100,
                "explanation": "Fake Agent 3 批改：逻辑清晰完整。",
                "hit_points": ["核心要点完整"],
                "missed_points": [],
                "used_tool_lookup": False,
                "source_citations": [],
            },
            ensure_ascii=False,
        )
    if role == "chunk_summary":
        return json.dumps(
            {"summary": "QA 模拟切片核心概念与公式摘要"},
            ensure_ascii=False,
        )
    if role == "planner":
        chunk_ids = list(dict.fromkeys(re.findall(r"切片ID[:：]\s*([^\s|]+)", user_text)))
        if not chunk_ids:
            chunk_ids = list(dict.fromkeys(re.findall(r"\[(C\d+)\]", user_text)))
        return json.dumps(
            {
                "modules": [
                    {
                        "title": "QA核心模块",
                        "summary": "QA 自动规划模块摘要",
                        "source_chunk_ids": chunk_ids,
                        "source_doc_ids": [],
                    }
                ]
            },
            ensure_ascii=False,
        )
    if role == "agent1" and STATE.stream_chunk_delay_sec >= 0.05:
        return (
            "这是用于流式输出中断压测的模拟长回复，包含核心原理、边界条件、工程权衡与实践注意事项，用于确保前端在多个分块期间稳定显示停止按钮。"
            * 2
        )
    return f"Fake LLM reply (role={role}, call={call_idx})."


@app.post("/_qa/reset")
async def qa_reset() -> dict[str, str]:
    """Reset recorded requests and fault-injection state."""
    STATE.reset()
    return {"status": "reset"}


@app.post("/_qa/config")
async def qa_config(request: Request) -> dict[str, Any]:
    """Configure delays and deterministic global or per-role fault injection."""
    body = await request.json()
    if "delay_sec" in body:
        STATE.delay_sec = float(body["delay_sec"])
    if "stream_chunk_delay_sec" in body:
        STATE.stream_chunk_delay_sec = float(body["stream_chunk_delay_sec"])
    if "role_delays" in body:
        STATE.role_delays = {str(k): float(v) for k, v in body["role_delays"].items()}
    if "rate_limit_calls" in body:
        STATE.rate_limit_calls = {int(x) for x in body["rate_limit_calls"]}
    if "malformed_json_calls" in body:
        STATE.malformed_json_calls = {int(x) for x in body["malformed_json_calls"]}
    if "fail_calls" in body:
        STATE.fail_calls = {int(x) for x in body["fail_calls"]}
    if "role_rate_limit_calls" in body:
        STATE.role_rate_limit_calls = {
            str(k): {int(x) for x in v}
            for k, v in body["role_rate_limit_calls"].items()
        }
    if "role_malformed_calls" in body:
        STATE.role_malformed_calls = {
            str(k): {int(x) for x in v}
            for k, v in body["role_malformed_calls"].items()
        }
    if "role_fail_calls" in body:
        STATE.role_fail_calls = {
            str(k): {int(x) for x in v} for k, v in body["role_fail_calls"].items()
        }
    return {"ok": True, "call_count": STATE.call_count}


@app.get("/_qa/requests")
async def qa_requests() -> dict[str, Any]:
    """Return all recorded chat completion requests for prefix/trace assertions."""
    return {"count": len(STATE.requests), "requests": STATE.requests}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Any:
    """OpenAI-compatible /v1/chat/completions endpoint with streaming, tool_calls, and fault injection."""
    body = await request.json()
    STATE.call_count += 1
    call_idx = STATE.call_count
    messages = body.get("messages") or []
    tools = body.get("tools") or []
    model = str(body.get("model") or "qa-mock-model")
    stream = bool(body.get("stream"))
    role = _detect_role(messages, bool(tools))
    STATE.role_counts[role] += 1
    role_idx = STATE.role_counts[role]

    STATE.requests.append(
        {
            "call_index": call_idx,
            "role_index": role_idx,
            "role": role,
            "model": model,
            "stream": stream,
            "messages": messages,
            "has_tools": bool(tools),
            "timestamp": time.time(),
        }
    )

    extra_delay = STATE.role_delays.get(role, STATE.delay_sec)
    if extra_delay > 0:
        await asyncio.sleep(extra_delay)

    if call_idx in STATE.rate_limit_calls or role_idx in STATE.role_rate_limit_calls.get(role, set()):
        raise HTTPException(
            status_code=429,
            detail={"error": {"message": "QA injected 429 rate limit", "type": "rate_limit_error"}},
        )
    if call_idx in STATE.fail_calls or role_idx in STATE.role_fail_calls.get(role, set()):
        raise HTTPException(
            status_code=500,
            detail={"error": {"message": "QA injected 500 internal error", "type": "server_error"}},
        )

    tool_calls = _maybe_build_agent1_tool_call(messages) if role == "agent1" else None
    is_malformed = call_idx in STATE.malformed_json_calls or role_idx in STATE.role_malformed_calls.get(role, set())
    if is_malformed:
        content = '{"questions": [{"question_type": "single_choice", "stem": "TRUNCATED...'
    elif tool_calls is not None:
        content = ""
    else:
        content = _build_role_content(role, messages, call_idx)

    comp_id = f"chatcmpl-qa-{call_idx}"
    usage = {
        "prompt_tokens": 120,
        "completion_tokens": 40,
        "total_tokens": 160,
        "prompt_tokens_details": {"cached_tokens": 80 if call_idx > 1 else 0},
    }

    if not stream:
        msg_obj: dict[str, Any] = {"role": "assistant", "content": content or None}
        if tool_calls is not None:
            msg_obj["tool_calls"] = tool_calls
        return JSONResponse(
            {
                "id": comp_id,
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": msg_obj,
                        "finish_reason": "tool_calls" if tool_calls else "stop",
                    }
                ],
                "usage": usage,
            }
        )

    async def _sse_gen() -> AsyncIterator[bytes]:
        if tool_calls is not None:
            tc_frame = {
                "id": comp_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": tool_calls[0]["id"],
                                    "type": "function",
                                    "function": tool_calls[0]["function"],
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ],
            }
            yield f"data: {json.dumps(tc_frame, ensure_ascii=False)}\n\n".encode()
            final_tc = {
                "id": comp_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                "usage": usage,
            }
            yield f"data: {json.dumps(final_tc, ensure_ascii=False)}\n\n".encode()
            yield b"data: [DONE]\n\n"
            return

        chunk_size = 4 if STATE.stream_chunk_delay_sec >= 0.05 else max(8, len(content) // 3)
        for i in range(0, len(content), chunk_size):
            piece = content[i : i + chunk_size]
            frame = {
                "id": comp_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(frame, ensure_ascii=False)}\n\n".encode()
            await asyncio.sleep(STATE.stream_chunk_delay_sec)

        final_frame = {
            "id": comp_id,
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": usage,
        }
        yield f"data: {json.dumps(final_frame, ensure_ascii=False)}\n\n".encode()
        yield b"data: [DONE]\n\n"

    return StreamingResponse(_sse_gen(), media_type="text/event-stream")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=18081)
