"""Reviewer Agent (Critic) for checking generated questions before persistence."""

import json
from typing import Optional

from pydantic import BaseModel, Field

from src.core.llm_client import call_llm_structured
from src.quiz.generator import GeneratedQuestion


class ReviewItem(BaseModel):
    """Quality review verdict for a single generated question."""

    index: int = Field(..., ge=0, description="题目在批次中的 0-based 索引")
    passed: bool = Field(..., description="是否通过质检")
    rejection_reason: str = Field(
        "", description="若未通过，给出具体驳回原因与修改建议"
    )


class BatchReviewOutput(BaseModel):
    """Structured review verdicts for a batch of questions."""

    reviews: list[ReviewItem] = Field(default_factory=list)


async def review_batch_questions(
    module_title: str,
    module_text: str,
    questions: list[GeneratedQuestion],
    reference_stems: Optional[list[str]] = None,
    usage_context: Optional[dict[str, Optional[str]]] = None,
) -> list[ReviewItem]:
    """Review generated questions for scope alignment, consistency, and reference collision."""
    if not questions:
        return []

    items_payload = [
        {
            "index": idx,
            "question_type": q.question_type,
            "stem": q.stem,
            "options": q.options,
            "correct_answer": q.correct_answer,
            "answer_hint": q.answer_hint,
            "source_chunk_ids": q.source_chunk_ids,
        }
        for idx, q in enumerate(questions)
    ]

    ref_text = "\n".join(f"- {s}" for s in (reference_stems or [])[:30]) or "（无参考题库）"
    system_prompt = (
        "你是 DOC2Drill 的出题质检专家（Reviewer Agent）。请严格从以下三个维度逐题审查：\n"
        "1. 是否紧扣给定关联原文切片且未超纲（优先对照每题声明的 source_chunk_ids 对应 [C*] 原文核实依据）："
        "题干、正确选项与标准答案中的每一项技术结论、公式或工程做法都必须在对应原文中有直接依据；"
        "凡依赖外部常识外推、原文未提及的细节（如原文未涉及的部署优化或推理期权重合并等），必须判 passed=false。\n"
        "2. 题干、选项、标准答案与答案线索是否逻辑自洽、无歧义（单选只有唯一最佳答案，多选答案准确），且题干未泄露 `[C1]`、`[图片 id=...]` 等内部标记；"
        "若选择题出现'以上都对/以上都不对'或明显凑数选项，或填空题属于多个不同概念都算对的开放式填空，必须判 passed=false。\n"
        "3. 是否与参考题库发生实质撞题：若题干设问、考察切入点与参考题库原题几乎一致（含仅做同义词改写）则判为不通过；"
        "但允许对同一知识点换用不同场景、题型或推理角度出的变式题。\n"
        "请快速对照原文直接给出布尔结论：通过的题目 rejection_reason 留空；未通过题仅用 1 句话指出具体缺陷与最小改法，无需冗长推演。\n\n"
        f"【参考题库已有原题（防实质撞题）】\n{ref_text}"
    )
    user_prompt = (
        f"【知识模块】{module_title}\n\n"
        f"【关联原文切片】\n{module_text[:32000]}\n\n"
        f"【待审查题目列表】\n{json.dumps(items_payload, ensure_ascii=False)}"
    )

    result = await call_llm_structured(
        system_prompt,
        user_prompt,
        BatchReviewOutput,
        role="agent1",
        temperature=0.1,
        max_tokens=2048,
        max_retries=1,
        reasoning_effort="low",
        usage_context=usage_context,
    )
    by_idx = {item.index: item for item in result.reviews}
    return [
        by_idx.get(i, ReviewItem(index=i, passed=True, rejection_reason=""))
        for i in range(len(questions))
    ]
