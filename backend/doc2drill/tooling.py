"""Minimal typed tool registry and execution harness for agentic chat."""

import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from loguru import logger
from pydantic import BaseModel, ValidationError

from doc2drill.config import get_project_config
from doc2drill.exceptions import (
    AuthenticationError,
    ConfigurationError,
    InvalidInputError,
    NotFoundError,
)


@dataclass(frozen=True)
class ToolSpec:
    """Definition of a callable domain/orchestration tool."""

    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[Any, Any], Awaitable[dict[str, Any]]]
    is_mutating: bool = False


class ToolRegistry:
    """Registry exporting OpenAI function schemas and executing validated calls."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        """Register a tool specification by unique name."""
        self._specs[spec.name] = spec

    def get(self, name: str) -> Optional[ToolSpec]:
        """Look up a registered tool by name."""
        return self._specs.get(name)

    def to_openai_tools(self) -> list[dict[str, Any]]:
        """Export OpenAI-compatible function tool definitions."""
        tools: list[dict[str, Any]] = []
        for spec in self._specs.values():
            schema = spec.args_model.model_json_schema()
            schema.pop("title", None)
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": schema,
                    },
                }
            )
        return tools

    async def execute(
        self,
        name: str,
        raw_arguments: str,
        ctx: Any,
        *,
        max_result_chars: Optional[int] = None,
    ) -> tuple[str, bool]:
        """Parse, validate, execute, and serialize a single tool call."""
        spec = self._specs.get(name)
        if spec is None:
            return (
                json.dumps({"ok": False, "error": f"未知工具: {name}"}, ensure_ascii=False),
                False,
            )

        try:
            parsed = json.loads(raw_arguments or "{}")
        except json.JSONDecodeError as exc:
            return (
                json.dumps(
                    {"ok": False, "error": f"工具参数 JSON 解析失败: {exc}"},
                    ensure_ascii=False,
                ),
                False,
            )

        if not isinstance(parsed, dict):
            return (
                json.dumps(
                    {"ok": False, "error": "工具参数必须为 JSON 对象"},
                    ensure_ascii=False,
                ),
                False,
            )

        try:
            validated = spec.args_model.model_validate(parsed)
        except ValidationError as exc:
            err_parts = [
                f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', '')}"
                for err in exc.errors()
            ]
            return (
                json.dumps(
                    {"ok": False, "error": f"参数校验失败: {'; '.join(err_parts)}"},
                    ensure_ascii=False,
                ),
                False,
            )

        try:
            result = await spec.handler(validated, ctx)
        except (AuthenticationError, ConfigurationError):
            raise
        except (InvalidInputError, NotFoundError) as exc:
            return (
                json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                False,
            )
        except Exception as exc:
            logger.exception(f"Tool '{name}' failed unexpectedly: {exc}")
            return (
                json.dumps(
                    {"ok": False, "error": f"工具执行失败: {exc}"},
                    ensure_ascii=False,
                ),
                False,
            )

        limit = (
            max_result_chars
            if max_result_chars is not None
            else get_project_config().llm.chat_tool_result_max_chars
        )
        serialized = json.dumps(result, ensure_ascii=False)
        if limit > 0 and len(serialized) > limit:
            serialized = (
                serialized[:limit]
                + "\n... [工具返回已截断，请缩小过滤条件重新查询]"
            )
        ok = bool(result.get("ok", True))
        return serialized, ok
