"""Agent 3: Lightweight asynchronous grading and explanation."""

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

from doc2drill.llm_client import call_llm_structured


class GradingOutput(BaseModel):
    """Structured grading output returned by Agent 3."""

    verdict: Literal["correct", "partial", "incorrect"]
    score: int = Field(..., ge=0, le=100, description="百分制得分 0~100")
    explanation: str = Field(..., min_length=1, description="简洁清晰的判分说明与解析")


async def grade_attempt(
    question_type: str,
    stem: str,
    options: list[str] | None,
    correct_answer: Any,
    answer_hint: str,
    user_answer: Any,
) -> GradingOutput:
    """Grade a single attempt using only question, answer hint, and user response."""
    system_prompt = (
        "你是 DOC2Drill 的异步批改专家（Agent 3）。请仅根据题干、标准答案与答案线索，"
        "对用户的作答进行客观判分与简明解析。\n"
        "判分规则：\n"
        "1. 完全正确 verdict='correct'，score=100。\n"
        "2. 简答/多选/多空题答对部分要点 verdict='partial'，score 取 1~99。\n"
        "3. 错误或未作答有效内容 verdict='incorrect'，score=0。\n"
        "4. explanation 控制在 150 字以内，直击正误原因与核心知识点，不要长篇大论。"
    )

    options_text = "\n".join(options) if options else "（无选项）"
    user_prompt = (
        f"【题型】{question_type}\n"
        f"【题干】{stem}\n"
        f"【选项】\n{options_text}\n"
        f"【标准答案】{json.dumps(correct_answer, ensure_ascii=False)}\n"
        f"【答案线索/采分要点】{answer_hint}\n"
        f"【用户作答】{json.dumps(user_answer, ensure_ascii=False)}"
    )

    return await call_llm_structured(
        system_prompt,
        user_prompt,
        GradingOutput,
        role="agent3",
        temperature=0.1,
        max_tokens=1024,
        max_retries=1,
    )
