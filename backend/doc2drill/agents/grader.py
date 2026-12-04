"""Agent 3: Differentiated local rule matching + async semantic/rubric grading."""

import json
import re
import unicodedata
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from doc2drill.llm_client import call_llm_structured

WHITESPACE_RE = re.compile(r"\s+")
PUNCT_TRANS = str.maketrans(
    {
        "，": ",",
        "。": ".",
        "；": ";",
        "：": ":",
        "（": "(",
        "）": ")",
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "、": ",",
    }
)


class GradingOutput(BaseModel):
    """Structured grading output returned by Agent 3."""

    verdict: Literal["correct", "partial", "incorrect"]
    score: int = Field(..., ge=0, le=100, description="百分制得分 0~100")
    hit_points: list[str] = Field(
        default_factory=list, description="已命中的采分要点（简答题适用）"
    )
    missed_points: list[str] = Field(
        default_factory=list, description="遗漏或错误的要点（简答题适用）"
    )
    explanation: str = Field(
        ..., min_length=1, description="150字以内的简洁判分说明与核心解析"
    )


def _normalize_choice_token(val: Any) -> str:
    text = str(val).strip().upper()
    if not text:
        return ""
    first = text[0]
    if first in "ABCDEFGH" and (len(text) == 1 or text[1] in ".、: "):
        return first
    return text


def _normalize_fill_blank(val: Any) -> str:
    text = unicodedata.normalize("NFKC", str(val)).translate(PUNCT_TRANS)
    return WHITESPACE_RE.sub("", text).strip().lower()


def try_local_grade(
    question_type: str, correct_answer: Any, user_answer: Any
) -> Optional[tuple[bool, str]]:
    """Attempt zero-cost local rule grading.

    Returns:
        (True/False, explanation) for choice questions;
        (True, explanation) when fill_blank matches exact rule;
        None when Agent 3 LLM grading is required.
    """
    if question_type == "single_choice":
        expected = _normalize_choice_token(correct_answer)
        actual = _normalize_choice_token(user_answer)
        if actual == expected:
            return True, "回答正确（本地精确匹配，0 API 开销）"
        return False, "与标准答案不匹配，正在异步生成详细错因解析..."

    if question_type == "multiple_choice":
        exp_list = (
            correct_answer if isinstance(correct_answer, list) else [correct_answer]
        )
        act_list = user_answer if isinstance(user_answer, list) else [user_answer]
        exp_set = {_normalize_choice_token(x) for x in exp_list if str(x).strip()}
        act_set = {_normalize_choice_token(x) for x in act_list if str(x).strip()}
        if act_set == exp_set:
            return True, "回答正确（本地多选精确匹配，0 API 开销）"
        return False, "与标准答案不匹配，正在异步生成详细错因解析..."

    if question_type == "fill_blank":
        exp_candidates = (
            correct_answer if isinstance(correct_answer, list) else [correct_answer]
        )
        act_norm = _normalize_fill_blank(
            " ".join(user_answer) if isinstance(user_answer, list) else user_answer
        )
        if not act_norm:
            return None
        for cand in exp_candidates:
            if _normalize_fill_blank(cand) == act_norm:
                return True, "回答正确（规则标准化精确匹配，0 API 开销）"
        # Fall back to Agent 3 for semantic equivalence check.
        return None

    return None


async def grade_attempt(
    question_type: str,
    stem: str,
    options: list[str] | None,
    correct_answer: Any,
    answer_hint: str,
    user_answer: Any,
    rubric_points: Optional[list[dict[str, Any]]] = None,
    usage_context: Optional[dict[str, Optional[str]]] = None,
) -> GradingOutput:
    """Grade a single attempt or generate concise explanation for an incorrect choice."""
    system_prompt = (
        "你是 DOC2Drill 的异步批改与解析专家（Agent 3）。请仅根据题干、标准答案与答案线索，"
        "对用户作答进行客观判分与简明解析。\n"
        "严格要求：\n"
        "1. 完全正确 verdict='correct'，score=100。\n"
        "2. 简答/多选/多空答对部分要点 verdict='partial'，score 取 1~99；错误 verdict='incorrect'，score=0。\n"
        "3. 若提供了 rubric_points（简答题采分点），必须逐条核对并在 hit_points 与 missed_points 中列出命中与遗漏要点。\n"
        "4. 若为填空题，需做语义等价判断（识别同义词、中英文缩写/全称与等价表述）。\n"
        "5. explanation 必须精炼：核心结论 + 最多 3 条要点，总字数严格控制在 150 字以内。"
    )

    options_text = "\n".join(options) if options else "（无选项）"
    rubric_text = (
        json.dumps(rubric_points, ensure_ascii=False) if rubric_points else "（无）"
    )
    user_prompt = (
        f"【题型】{question_type}\n"
        f"【题干】{stem}\n"
        f"【选项】\n{options_text}\n"
        f"【标准答案】{json.dumps(correct_answer, ensure_ascii=False)}\n"
        f"【答案线索】{answer_hint}\n"
        f"【结构化采分点 Rubric】{rubric_text}\n"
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
        usage_context=usage_context,
    )
