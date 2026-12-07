"""OpenAI-compatible async LLM client, error classification, and JSON parsing."""

import asyncio
import base64
import json
import re
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, AsyncIterator, Awaitable, Callable, Optional, Type, TypeVar

from loguru import logger
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
)
from openai import (
    AuthenticationError as OpenAIAuthError,
)
from openai import (
    RateLimitError as OpenAIRateLimitError,
)
from pydantic import BaseModel, Field, ValidationError

from src.core.config import get_model_env_config, get_project_config
from src.core.database import get_connection, utc_now_iso
from src.core.exceptions import (
    AuthenticationError,
    ConfigurationError,
    Doc2DrillError,
    ExternalServiceError,
    RateLimitError,
)
from src.core.tooling import ToolRegistry

T = TypeVar("T", bound=BaseModel)

THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class ResolvedLLMConfig:
    """Resolved runtime LLM connection parameters."""

    base_url: str
    api_key: str
    model: str


def clean_thinking_content(raw_text: str) -> str:
    """Strip extended-thinking tags and markdown code fences from model output."""
    text = THINK_TAG_RE.sub("", raw_text).strip()
    fence_match = JSON_FENCE_RE.search(text)
    if fence_match:
        return fence_match.group(1).strip()
    return text


def classify_error(exc: Exception) -> tuple[type[Doc2DrillError], str]:
    """Map provider exceptions to user-safe typed domain exceptions."""
    if isinstance(exc, OpenAIAuthError):
        return AuthenticationError, "LLM API 认证失败，请检查 API Key 是否有效"
    if isinstance(exc, OpenAIRateLimitError):
        return RateLimitError, "LLM API 触发限流，请稍后重试"
    if isinstance(exc, (APITimeoutError, APIConnectionError)):
        return ExternalServiceError, "无法连接至 LLM API 服务或请求超时"
    if isinstance(exc, APIStatusError):
        return ExternalServiceError, f"LLM API 返回异常状态 ({exc.status_code})"
    return ExternalServiceError, f"LLM 调用失败: {str(exc)}"


async def get_llm_config(role: str = "default") -> ResolvedLLMConfig:
    """Load LLM configuration from .env and validate required fields."""
    env_cfg = get_model_env_config()
    role_model = {
        "agent1": env_cfg.agent1_model,
        "agent2": env_cfg.agent2_model,
        "agent3": env_cfg.agent3_model,
    }.get(role)
    model = (role_model or env_cfg.default_model or "").strip()
    api_key = env_cfg.api_key.strip()
    base_url = env_cfg.base_url.strip()

    if not api_key or not model:
        raise ConfigurationError(
            "请先在项目根目录 .env 文件中配置 LLM_API_KEY 与 LLM_DEFAULT_MODEL"
        )

    return ResolvedLLMConfig(
        base_url=base_url or "https://api.openai.com/v1",
        api_key=api_key,
        model=model,
    )


async def _record_usage(
    role: str,
    model: str,
    usage: Any,
    latency_ms: int,
    usage_context: Optional[dict[str, Optional[str]]],
) -> None:
    """Persist token usage, cached_tokens, and estimated cost to llm_usage_logs."""
    if usage is None:
        return
    try:
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        cached_tokens = int(getattr(usage, "prompt_cache_hit_tokens", 0) or 0)
        details = getattr(usage, "prompt_tokens_details", None)
        if cached_tokens == 0 and details is not None:
            cached_tokens = int(getattr(details, "cached_tokens", 0) or 0)

        pricing = get_project_config().pricing
        model_rates = pricing.models.get(model, {})
        in_rate = model_rates.get("input_per_1m", pricing.default_input_per_1m)
        cached_rate = model_rates.get(
            "cached_input_per_1m", pricing.default_cached_input_per_1m
        )
        out_rate = model_rates.get("output_per_1m", pricing.default_output_per_1m)

        uncached_input = max(0, prompt_tokens - cached_tokens)
        estimated_cost = (
            uncached_input * in_rate
            + cached_tokens * cached_rate
            + completion_tokens * out_rate
        ) / 1_000_000.0

        ctx = usage_context or {}
        async with get_connection() as conn:
            await conn.execute(
                """
                INSERT INTO llm_usage_logs
                (id, conversation_id, quiz_set_id, agent_role, model,
                 input_tokens, cached_tokens, output_tokens, estimated_cost,
                 latency_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    ctx.get("conversation_id"),
                    ctx.get("quiz_set_id"),
                    role,
                    model,
                    prompt_tokens,
                    cached_tokens,
                    completion_tokens,
                    round(estimated_cost, 6),
                    latency_ms,
                    utc_now_iso(),
                ),
            )
            await conn.commit()
    except Exception as exc:
        logger.warning(f"Failed to record LLM usage: {exc}")


async def call_llm_text(
    system_prompt: str,
    user_prompt: str,
    *,
    role: str = "default",
    temperature: float = 0.3,
    max_tokens: int = 4096,
    usage_context: Optional[dict[str, Optional[str]]] = None,
) -> str:
    """Invoke the configured chat completion endpoint and return plain text."""
    cfg = await get_llm_config(role)
    timeout_sec = get_project_config().llm.request_timeout_sec
    client = AsyncOpenAI(
        api_key=cfg.api_key, base_url=cfg.base_url, timeout=timeout_sec
    )
    try:
        t0 = time.perf_counter()
        response = await client.chat.completions.create(
            model=cfg.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        await _record_usage(role, cfg.model, response.usage, latency_ms, usage_context)
        content = response.choices[0].message.content or ""
        return THINK_TAG_RE.sub("", content).strip()
    except Doc2DrillError:
        raise
    except Exception as exc:
        exc_cls, msg = classify_error(exc)
        raise exc_cls(msg) from exc
    finally:
        await client.close()


def _build_user_content(
    user_prompt: str, images: Optional[list[tuple[str, bytes]]] = None
) -> Any:
    """Build plain text or OpenAI-compatible multimodal user content."""
    if not images:
        return user_prompt
    content: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
    for mime_type, raw_bytes in images:
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime_type};base64,{b64}"},
            }
        )
    return content


def _build_chat_messages(
    system_prompt: str,
    user_prompt: str,
    *,
    history_messages: Optional[list[dict[str, Any]]] = None,
    images: Optional[list[tuple[str, bytes]]] = None,
) -> list[dict[str, Any]]:
    """Build OpenAI-compatible system, filtered history, and multimodal user messages."""
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for h_msg in history_messages or []:
        h_role = str(h_msg.get("role") or "").strip()
        h_content = str(h_msg.get("content") or "")
        if h_role in ("user", "assistant") and h_content:
            messages.append({"role": h_role, "content": h_content})
    messages.append(
        {"role": "user", "content": _build_user_content(user_prompt, images)}
    )
    return messages


@asynccontextmanager
async def _managed_llm_client(
    role: str,
) -> AsyncIterator[tuple[AsyncOpenAI, ResolvedLLMConfig]]:
    """Resolve role config, yield an AsyncOpenAI client, and close it cleanly."""
    cfg = await get_llm_config(role)
    timeout_sec = get_project_config().llm.request_timeout_sec
    client = AsyncOpenAI(
        api_key=cfg.api_key, base_url=cfg.base_url, timeout=timeout_sec
    )
    try:
        yield client, cfg
    finally:
        await client.close()


def _is_reasoning_effort_unsupported(exc: Exception) -> bool:
    """Detect HTTP 400 errors caused by an upstream gateway rejecting reasoning_effort."""
    status = getattr(exc, "status_code", None)
    if status is not None and int(status) != 400:
        return False
    msg = str(exc).lower()
    if "reasoning_effort" not in msg:
        return False
    return any(
        hint in msg
        for hint in ("unrecognized", "unknown", "unsupported", "not supported", "invalid", "extra")
    )


async def _invoke_completion(
    client: AsyncOpenAI,
    *,
    role: str,
    model: str,
    req_kwargs: dict[str, Any],
    usage_context: Optional[dict[str, Optional[str]]],
) -> Any:
    """Invoke non-streaming completion, record token usage, and classify errors."""
    active_kwargs = dict(req_kwargs)
    try:
        t0 = time.perf_counter()
        try:
            response = await client.chat.completions.create(**active_kwargs)
        except Exception as exc:
            if "reasoning_effort" in active_kwargs and _is_reasoning_effort_unsupported(exc):
                logger.warning(
                    f"Model/gateway rejected reasoning_effort for role={role}, retrying without it: {exc}"
                )
                active_kwargs.pop("reasoning_effort", None)
                t0 = time.perf_counter()
                response = await client.chat.completions.create(**active_kwargs)
            else:
                raise
        latency_ms = int((time.perf_counter() - t0) * 1000)
        await _record_usage(role, model, response.usage, latency_ms, usage_context)
        return response
    except Doc2DrillError:
        raise
    except Exception as exc:
        exc_cls, msg = classify_error(exc)
        raise exc_cls(msg) from exc


async def call_llm_structured(
    system_prompt: str,
    user_prompt: str,
    schema_model: Type[T],
    *,
    role: str = "default",
    temperature: float = 0.2,
    max_tokens: int = 4096,
    max_retries: int = 2,
    reasoning_effort: Optional[str] = None,
    history_messages: Optional[list[dict[str, Any]]] = None,
    images: Optional[list[tuple[str, bytes]]] = None,
    usage_context: Optional[dict[str, Optional[str]]] = None,
) -> T:
    """Invoke the LLM and validate JSON output against a Pydantic v2 schema."""
    schema_hint = json.dumps(schema_model.model_json_schema(), ensure_ascii=False)
    full_system = (
        f"{system_prompt}\n\n"
        "必须严格输出合法的 JSON 对象，不要包含任何额外解释或 Markdown 标记以外的文字。"
        f"输出必须符合以下 JSON Schema：\n{schema_hint}"
    )
    messages = _build_chat_messages(
        full_system,
        user_prompt,
        history_messages=history_messages,
        images=images,
    )

    last_error = ""
    current_max_tokens = max_tokens
    async with _managed_llm_client(role) as (client, cfg):
        for attempt in range(max_retries + 1):
            req_kwargs: dict[str, Any] = {
                "model": cfg.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": current_max_tokens,
            }
            if reasoning_effort:
                req_kwargs["reasoning_effort"] = reasoning_effort

            response = await _invoke_completion(
                client,
                role=role,
                model=cfg.model,
                req_kwargs=req_kwargs,
                usage_context=usage_context,
            )

            choice = response.choices[0]
            finish_reason = getattr(choice, "finish_reason", None)
            raw = choice.message.content or ""
            cleaned = clean_thinking_content(raw)
            if not cleaned:
                last_error = (
                    f"模型输出因达到 max_tokens={current_max_tokens} 上限被截断，未产出完整 JSON"
                    if finish_reason == "length"
                    else "模型返回空内容，未产出合法 JSON"
                )
                if attempt >= max_retries:
                    break
                if finish_reason == "length":
                    current_max_tokens = min(
                        8192, max(current_max_tokens * 2, current_max_tokens + 1024)
                    )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"{last_error}。请大幅精简内部思考过程并压缩文本字段长度，"
                            "直接输出完整且合法的 JSON 对象。"
                        ),
                    }
                )
                continue

            try:
                data = json.loads(cleaned)
                return schema_model.model_validate(data)
            except (json.JSONDecodeError, ValidationError) as parse_exc:
                last_error = str(parse_exc)
                if attempt >= max_retries:
                    break
                if finish_reason == "length":
                    current_max_tokens = min(
                        8192, max(current_max_tokens * 2, current_max_tokens + 1024)
                    )
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"上一次输出因达到 max_tokens={current_max_tokens} 截断导致 JSON 不完整。"
                                "请精简思考与冗余描述，直接输出完整且合法的 JSON 对象。"
                            ),
                        }
                    )
                else:
                    # Feed validation failure back to the model for targeted repair.
                    messages.append({"role": "assistant", "content": raw})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"上一次输出的 JSON 校验失败，错误信息：{last_error}\n"
                                "请严格按照 Schema 修复并仅输出合法 JSON 对象。"
                            ),
                        }
                    )
        raise ExternalServiceError(f"模型输出结构化 JSON 连续失败: {last_error}")


async def call_llm_structured_with_tools(
    system_prompt: str,
    user_prompt: str,
    schema_model: Type[T],
    *,
    tools: list[dict[str, Any]],
    tool_executor: Callable[[str, dict[str, Any]], Awaitable[str]],
    role: str = "default",
    temperature: float = 0.1,
    max_tokens: int = 1024,
    max_tool_rounds: int = 2,
    usage_context: Optional[dict[str, Optional[str]]] = None,
) -> tuple[T, bool]:
    """Invoke LLM with optional tool-use loop, then validate final structured JSON."""
    schema_hint = json.dumps(schema_model.model_json_schema(), ensure_ascii=False)
    full_system = (
        f"{system_prompt}\n\n"
        "当不需要调用工具或工具调用核实完毕后，必须严格输出合法的 JSON 对象，不要包含额外解释。"
        f"输出必须符合以下 JSON Schema：\n{schema_hint}"
    )
    messages = _build_chat_messages(full_system, user_prompt)

    used_tools = False
    last_error = ""
    async with _managed_llm_client(role) as (client, cfg):
        for round_idx in range(max_tool_rounds + 2):
            kwargs: dict[str, Any] = {
                "model": cfg.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if round_idx < max_tool_rounds:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = "auto"
            response = await _invoke_completion(
                client,
                role=role,
                model=cfg.model,
                req_kwargs=kwargs,
                usage_context=usage_context,
            )

            choice_msg = response.choices[0].message
            tool_calls = getattr(choice_msg, "tool_calls", None)
            if tool_calls and round_idx < max_tool_rounds:
                used_tools = True
                messages.append(
                    {
                        "role": "assistant",
                        "content": choice_msg.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.function.name,
                                    "arguments": tc.function.arguments,
                                },
                            }
                            for tc in tool_calls
                        ],
                    }
                )
                for tc in tool_calls:
                    try:
                        args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    tool_result = await tool_executor(tc.function.name, args)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": tool_result,
                        }
                    )
                continue

            raw = choice_msg.content or ""
            cleaned = clean_thinking_content(raw)
            try:
                data = json.loads(cleaned)
                return schema_model.model_validate(data), used_tools
            except (json.JSONDecodeError, ValidationError) as parse_exc:
                last_error = str(parse_exc)
                messages.append({"role": "assistant", "content": raw})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"上一次输出的 JSON 校验失败，错误信息：{last_error}\n"
                            "请严格按照 Schema 修复并仅输出合法 JSON 对象。"
                        ),
                    }
                )
        raise ExternalServiceError(f"模型输出结构化 JSON 连续失败: {last_error}")


async def call_llm_vision_text(
    system_prompt: str,
    user_prompt: str,
    images: list[tuple[str, bytes]],
    *,
    role: str = "agent2",
    temperature: float = 0.2,
    max_tokens: int = 1200,
    usage_context: Optional[dict[str, Optional[str]]] = None,
) -> str:
    """Invoke a multimodal chat completion endpoint with text and base64-encoded images."""
    messages = _build_chat_messages(system_prompt, user_prompt, images=images)
    async with _managed_llm_client(role) as (client, cfg):
        response = await _invoke_completion(
            client,
            role=role,
            model=cfg.model,
            req_kwargs={
                "model": cfg.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            },
            usage_context=usage_context,
        )
        content = response.choices[0].message.content or ""
        return THINK_TAG_RE.sub("", content).strip()


class ToolCallRecord(BaseModel):
    """Audit record for a single tool invocation inside a chat turn."""

    round_index: int
    tool_name: str
    is_mutating: bool
    ok: bool
    latency_ms: int


class ChatAgentRunResult(BaseModel):
    """Final Markdown reply and tool trace returned by call_llm_chat_with_tools."""

    reply: str
    used_tools: bool = False
    tool_calls_log: list[ToolCallRecord] = Field(default_factory=list)


class ThinkTagStreamFilter:
    """Stateful streaming filter stripping <think>...</think> across arbitrary chunks."""

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self.in_think = False
        self._pending = ""

    @staticmethod
    def _suffix_prefix_len(lower_text: str, tag: str) -> int:
        max_k = min(len(lower_text), len(tag) - 1)
        for k in range(max_k, 0, -1):
            if lower_text.endswith(tag[:k]):
                return k
        return 0

    def feed(self, chunk: str) -> tuple[str, bool]:
        """Consume a delta chunk and return (visible_text, entered_think_now)."""
        if not chunk:
            return "", False
        buf = self._pending + chunk
        self._pending = ""
        visible_parts: list[str] = []
        entered_think_now = False

        while buf:
            lower_buf = buf.lower()
            if not self.in_think:
                idx = lower_buf.find(self._OPEN)
                if idx >= 0:
                    if idx > 0:
                        visible_parts.append(buf[:idx])
                    buf = buf[idx + len(self._OPEN) :]
                    self.in_think = True
                    entered_think_now = True
                    continue
                keep = self._suffix_prefix_len(lower_buf, self._OPEN)
                if keep > 0:
                    if len(buf) > keep:
                        visible_parts.append(buf[:-keep])
                    self._pending = buf[-keep:]
                else:
                    visible_parts.append(buf)
                break

            idx = lower_buf.find(self._CLOSE)
            if idx >= 0:
                buf = buf[idx + len(self._CLOSE) :]
                self.in_think = False
                continue
            keep = self._suffix_prefix_len(lower_buf, self._CLOSE)
            self._pending = buf[-keep:] if keep > 0 else ""
            break

        return "".join(visible_parts), entered_think_now

    def flush(self) -> str:
        """Flush any buffered non-thinking text at stream end."""
        out = "" if self.in_think else self._pending
        self._pending = ""
        return out


async def _stream_completion_round(
    client: AsyncOpenAI,
    req_kwargs: dict[str, Any],
    *,
    include_stream_usage: bool,
    on_event: Optional[Callable[[dict[str, Any]], Awaitable[None]]],
) -> tuple[str, str, list[Any], Optional[str], Any, bool]:
    """Execute one streaming chat completion round and reassemble delta tool_calls."""
    stream_kwargs = dict(req_kwargs)
    stream_kwargs["stream"] = True
    if include_stream_usage:
        stream_kwargs["stream_options"] = {"include_usage": True}

    try:
        stream = await client.chat.completions.create(**stream_kwargs)
    except APIStatusError as exc:
        if (
            include_stream_usage
            and exc.status_code in (400, 422)
            and "stream_options" in str(exc).lower()
        ):
            include_stream_usage = False
            stream_kwargs.pop("stream_options", None)
            stream = await client.chat.completions.create(**stream_kwargs)
        else:
            raise

    think_filter = ThinkTagStreamFilter()
    raw_parts: list[str] = []
    visible_parts: list[str] = []
    reasoning_parts: list[str] = []
    sent_thinking_status = False
    tool_calls_acc: dict[int, dict[str, str]] = {}
    final_usage: Any = None

    async for chunk in stream:
        if getattr(chunk, "usage", None) is not None:
            final_usage = chunk.usage
        choices = getattr(chunk, "choices", None) or []
        if not choices:
            continue
        delta = choices[0].delta

        delta_reasoning = getattr(delta, "reasoning_content", None)
        if delta_reasoning:
            reasoning_parts.append(str(delta_reasoning))
            if not sent_thinking_status and on_event is not None:
                sent_thinking_status = True
                await on_event(
                    {
                        "type": "status",
                        "stage": "thinking",
                        "label": "正在深度思考...",
                    }
                )

        delta_tcs = getattr(delta, "tool_calls", None) or []
        for tc_delta in delta_tcs:
            raw_idx = getattr(tc_delta, "index", None)
            idx = int(raw_idx) if raw_idx is not None else 0
            slot = tool_calls_acc.setdefault(
                idx, {"id": "", "name": "", "arguments": ""}
            )
            if getattr(tc_delta, "id", None):
                slot["id"] = str(tc_delta.id)
            fn = getattr(tc_delta, "function", None)
            if fn is not None:
                if getattr(fn, "name", None):
                    slot["name"] += str(fn.name)
                if getattr(fn, "arguments", None):
                    slot["arguments"] += str(fn.arguments)

        delta_content = getattr(delta, "content", None)
        if delta_content:
            text_chunk = str(delta_content)
            raw_parts.append(text_chunk)
            visible, entered_think = think_filter.feed(text_chunk)
            if entered_think and not sent_thinking_status and on_event is not None:
                sent_thinking_status = True
                await on_event(
                    {
                        "type": "status",
                        "stage": "thinking",
                        "label": "正在深度思考...",
                    }
                )
            if visible:
                visible_parts.append(visible)
                if on_event is not None:
                    await on_event({"type": "delta", "content": visible})

    tail = think_filter.flush()
    if tail:
        visible_parts.append(tail)
        if on_event is not None:
            await on_event({"type": "delta", "content": tail})

    reassembled_tcs = [
        SimpleNamespace(
            id=slot["id"] or f"call_{idx}",
            function=SimpleNamespace(name=slot["name"], arguments=slot["arguments"]),
        )
        for idx, slot in sorted(tool_calls_acc.items())
        if slot["name"]
    ]
    return (
        "".join(raw_parts),
        "".join(visible_parts),
        reassembled_tcs,
        "".join(reasoning_parts) or None,
        final_usage,
        include_stream_usage,
    )


async def call_llm_chat_with_tools(
    system_prompt: str,
    user_prompt: str,
    *,
    registry: ToolRegistry,
    tool_context: Any,
    role: str = "agent1",
    temperature: Optional[float] = None,
    max_tokens: int = 4096,
    max_tool_rounds: Optional[int] = None,
    history_messages: Optional[list[dict[str, Any]]] = None,
    images: Optional[list[tuple[str, bytes]]] = None,
    usage_context: Optional[dict[str, Optional[str]]] = None,
    on_event: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    stream_text: bool = False,
) -> ChatAgentRunResult:
    """Run native Markdown chat with multi-round function calling and usage tracking."""
    llm_cfg = get_project_config().llm
    resolved_temp = llm_cfg.qa_temperature if temperature is None else temperature
    resolved_rounds = (
        llm_cfg.chat_max_tool_rounds if max_tool_rounds is None else max_tool_rounds
    )
    openai_tools = registry.to_openai_tools()
    messages = _build_chat_messages(
        system_prompt,
        user_prompt,
        history_messages=history_messages,
        images=images,
    )

    used_tools = False
    tool_calls_log: list[ToolCallRecord] = []

    async def _run_single_tool(
        round_idx: int, tc: Any
    ) -> tuple[str, str, ToolCallRecord]:
        name = str(tc.function.name)
        spec = registry.get(name)
        is_mutating = bool(spec.is_mutating) if spec is not None else False
        if on_event is not None:
            await on_event(
                {
                    "type": "tool_start",
                    "id": str(tc.id),
                    "round": round_idx,
                    "tool": name,
                    "arguments": str(tc.function.arguments or "{}"),
                }
            )
        t_tool = time.perf_counter()
        output, ok = await registry.execute(
            name, str(tc.function.arguments or "{}"), tool_context
        )
        tool_ms = int((time.perf_counter() - t_tool) * 1000)
        if on_event is not None:
            await on_event(
                {
                    "type": "tool_end",
                    "id": str(tc.id),
                    "round": round_idx,
                    "tool": name,
                    "ok": ok,
                    "latency_ms": tool_ms,
                    "output": output,
                }
            )
        rec = ToolCallRecord(
            round_index=round_idx,
            tool_name=name,
            is_mutating=is_mutating,
            ok=ok,
            latency_ms=tool_ms,
        )
        return str(tc.id), output, rec

    include_stream_usage = True
    async with _managed_llm_client(role) as (client, cfg):
        for round_idx in range(resolved_rounds + 1):
            allow_tools = round_idx < resolved_rounds and len(openai_tools) > 0
            req_kwargs: dict[str, Any] = {
                "model": cfg.model,
                "messages": messages,
                "temperature": resolved_temp,
                "max_tokens": max_tokens,
            }
            if allow_tools:
                req_kwargs["tools"] = openai_tools
                req_kwargs["tool_choice"] = "auto"

            if stream_text:
                try:
                    t0 = time.perf_counter()
                    (
                        raw_content,
                        visible_text,
                        tool_calls,
                        reasoning_content,
                        usage_obj,
                        include_stream_usage,
                    ) = await _stream_completion_round(
                        client,
                        req_kwargs,
                        include_stream_usage=include_stream_usage,
                        on_event=on_event,
                    )
                    latency_ms = int((time.perf_counter() - t0) * 1000)
                    if usage_obj is None:
                        est_in = max(
                            1, len(json.dumps(messages, ensure_ascii=False)) // 2
                        )
                        est_out = max(1, len(raw_content) // 2)
                        usage_obj = SimpleNamespace(
                            prompt_tokens=est_in,
                            completion_tokens=est_out,
                            prompt_tokens_details=None,
                        )
                    await _record_usage(
                        role, cfg.model, usage_obj, latency_ms, usage_context
                    )
                except Doc2DrillError:
                    raise
                except Exception as exc:
                    exc_cls, msg = classify_error(exc)
                    raise exc_cls(msg) from exc
            else:
                response = await _invoke_completion(
                    client,
                    role=role,
                    model=cfg.model,
                    req_kwargs=req_kwargs,
                    usage_context=usage_context,
                )
                choice_msg = response.choices[0].message
                raw_content = choice_msg.content or ""
                visible_text = THINK_TAG_RE.sub("", raw_content).strip()
                tool_calls = getattr(choice_msg, "tool_calls", None) or []
                reasoning_content = getattr(choice_msg, "reasoning_content", None)

            if tool_calls and allow_tools:
                if stream_text and visible_text and on_event is not None:
                    await on_event({"type": "clear_draft"})
                used_tools = True
                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": raw_content,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            },
                        }
                        for tc in tool_calls
                    ],
                }
                if reasoning_content:
                    assistant_msg["reasoning_content"] = reasoning_content
                messages.append(assistant_msg)

                all_readonly = all(
                    (spec := registry.get(str(tc.function.name))) is not None
                    and not spec.is_mutating
                    for tc in tool_calls
                )
                if all_readonly and len(tool_calls) > 1:
                    executed = await asyncio.gather(
                        *[_run_single_tool(round_idx, tc) for tc in tool_calls]
                    )
                else:
                    executed = []
                    for tc in tool_calls:
                        executed.append(await _run_single_tool(round_idx, tc))

                for tc_id, output, rec in executed:
                    tool_calls_log.append(rec)
                    messages.append(
                        {"role": "tool", "tool_call_id": tc_id, "content": output}
                    )

                if round_idx + 1 == resolved_rounds:
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "已达到工具调用轮次上限，请直接基于以上获取到的全部信息，"
                                "使用清晰规范的 Markdown 输出最终答复。"
                            ),
                        }
                    )
                continue

            cleaned = visible_text.strip()
            if cleaned:
                return ChatAgentRunResult(
                    reply=cleaned,
                    used_tools=used_tools,
                    tool_calls_log=tool_calls_log,
                )

            if round_idx < resolved_rounds:
                messages.append(
                    {
                        "role": "user",
                        "content": "请直接输出清晰规范的 Markdown 回复文本。",
                    }
                )

        raise ExternalServiceError("模型未返回有效回复内容")
