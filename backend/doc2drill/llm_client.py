"""OpenAI-compatible async LLM client, error classification, and JSON parsing."""

import base64
import json
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional, Type, TypeVar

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
from pydantic import BaseModel, ValidationError

from doc2drill.config import get_model_env_config, get_project_config
from doc2drill.database import get_connection, utc_now_iso
from doc2drill.exceptions import (
    AuthenticationError,
    ConfigurationError,
    Doc2DrillError,
    ExternalServiceError,
    RateLimitError,
)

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


async def call_llm_structured(
    system_prompt: str,
    user_prompt: str,
    schema_model: Type[T],
    *,
    role: str = "default",
    temperature: float = 0.2,
    max_tokens: int = 4096,
    max_retries: int = 2,
    history_messages: Optional[list[dict[str, Any]]] = None,
    images: Optional[list[tuple[str, bytes]]] = None,
    usage_context: Optional[dict[str, Optional[str]]] = None,
) -> T:
    """Invoke the LLM and validate JSON output against a Pydantic v2 schema."""
    cfg = await get_llm_config(role)
    timeout_sec = get_project_config().llm.request_timeout_sec
    client = AsyncOpenAI(
        api_key=cfg.api_key, base_url=cfg.base_url, timeout=timeout_sec
    )
    schema_hint = json.dumps(schema_model.model_json_schema(), ensure_ascii=False)
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                f"{system_prompt}\n\n"
                "必须严格输出合法的 JSON 对象，不要包含任何额外解释或 Markdown 标记以外的文字。"
                f"输出必须符合以下 JSON Schema：\n{schema_hint}"
            ),
        },
    ]
    for h_msg in history_messages or []:
        h_role = str(h_msg.get("role") or "").strip()
        h_content = str(h_msg.get("content") or "")
        if h_role in ("user", "assistant") and h_content:
            messages.append({"role": h_role, "content": h_content})
    messages.append({"role": "user", "content": _build_user_content(user_prompt, images)})

    last_error = ""
    try:
        for attempt in range(max_retries + 1):
            try:
                t0 = time.perf_counter()
                response = await client.chat.completions.create(
                    model=cfg.model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                latency_ms = int((time.perf_counter() - t0) * 1000)
                await _record_usage(
                    role, cfg.model, response.usage, latency_ms, usage_context
                )
            except Doc2DrillError:
                raise
            except Exception as exc:
                exc_cls, msg = classify_error(exc)
                raise exc_cls(msg) from exc

            choice = response.choices[0]
            finish_reason = getattr(choice, "finish_reason", None)
            raw = choice.message.content or ""
            cleaned = clean_thinking_content(raw)
            if not cleaned:
                last_error = (
                    f"模型输出因达到 max_tokens={max_tokens} 上限被截断，未产出完整 JSON"
                    if finish_reason == "length"
                    else "模型返回空内容，未产出合法 JSON"
                )
                if attempt >= max_retries:
                    break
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
    finally:
        await client.close()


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
    cfg = await get_llm_config(role)
    timeout_sec = get_project_config().llm.request_timeout_sec
    client = AsyncOpenAI(
        api_key=cfg.api_key, base_url=cfg.base_url, timeout=timeout_sec
    )
    schema_hint = json.dumps(schema_model.model_json_schema(), ensure_ascii=False)
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                f"{system_prompt}\n\n"
                "当不需要调用工具或工具调用核实完毕后，必须严格输出合法的 JSON 对象，不要包含额外解释。"
                f"输出必须符合以下 JSON Schema：\n{schema_hint}"
            ),
        },
        {"role": "user", "content": user_prompt},
    ]

    used_tools = False
    last_error = ""
    try:
        for round_idx in range(max_tool_rounds + 2):
            try:
                t0 = time.perf_counter()
                kwargs: dict[str, Any] = {
                    "model": cfg.model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                }
                if round_idx < max_tool_rounds:
                    kwargs["tools"] = tools
                    kwargs["tool_choice"] = "auto"
                response = await client.chat.completions.create(**kwargs)
                latency_ms = int((time.perf_counter() - t0) * 1000)
                await _record_usage(
                    role, cfg.model, response.usage, latency_ms, usage_context
                )
            except Doc2DrillError:
                raise
            except Exception as exc:
                exc_cls, msg = classify_error(exc)
                raise exc_cls(msg) from exc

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
    finally:
        await client.close()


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
    cfg = await get_llm_config(role)
    timeout_sec = get_project_config().llm.request_timeout_sec
    client = AsyncOpenAI(
        api_key=cfg.api_key, base_url=cfg.base_url, timeout=timeout_sec
    )
    user_content = _build_user_content(user_prompt, images)
    messages: list[Any] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
    try:
        t0 = time.perf_counter()
        response = await client.chat.completions.create(
            model=cfg.model,
            messages=messages,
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
