"""OpenAI-compatible async LLM client, error classification, and JSON parsing."""

import json
import re
from dataclasses import dataclass
from typing import Type, TypeVar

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


async def call_llm_text(
    system_prompt: str,
    user_prompt: str,
    *,
    role: str = "default",
    temperature: float = 0.3,
    max_tokens: int = 4096,
) -> str:
    """Invoke the configured chat completion endpoint and return plain text."""
    cfg = await get_llm_config(role)
    timeout_sec = get_project_config().llm.request_timeout_sec
    client = AsyncOpenAI(
        api_key=cfg.api_key, base_url=cfg.base_url, timeout=timeout_sec
    )
    try:
        response = await client.chat.completions.create(
            model=cfg.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        content = response.choices[0].message.content or ""
        return THINK_TAG_RE.sub("", content).strip()
    except Doc2DrillError:
        raise
    except Exception as exc:
        exc_cls, msg = classify_error(exc)
        raise exc_cls(msg) from exc
    finally:
        await client.close()


async def call_llm_structured(
    system_prompt: str,
    user_prompt: str,
    schema_model: Type[T],
    *,
    role: str = "default",
    temperature: float = 0.2,
    max_tokens: int = 4096,
    max_retries: int = 2,
) -> T:
    """Invoke the LLM and validate JSON output against a Pydantic v2 schema."""
    cfg = await get_llm_config(role)
    timeout_sec = get_project_config().llm.request_timeout_sec
    client = AsyncOpenAI(
        api_key=cfg.api_key, base_url=cfg.base_url, timeout=timeout_sec
    )
    schema_hint = json.dumps(schema_model.model_json_schema(), ensure_ascii=False)
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": (
                f"{system_prompt}\n\n"
                "必须严格输出合法的 JSON 对象，不要包含任何额外解释或 Markdown 标记以外的文字。"
                f"输出必须符合以下 JSON Schema：\n{schema_hint}"
            ),
        },
        {"role": "user", "content": user_prompt},
    ]

    last_error = ""
    try:
        for attempt in range(max_retries + 1):
            try:
                response = await client.chat.completions.create(
                    model=cfg.model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
            except Doc2DrillError:
                raise
            except Exception as exc:
                exc_cls, msg = classify_error(exc)
                raise exc_cls(msg) from exc

            raw = response.choices[0].message.content or ""
            cleaned = clean_thinking_content(raw)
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
