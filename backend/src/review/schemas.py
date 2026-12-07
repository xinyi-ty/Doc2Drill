"""Review, usage, and weakness profile response schemas."""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class RoleUsageItem(BaseModel):
    """Aggregated token usage for a single agent role."""

    agent_role: str
    calls: int
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    estimated_cost: float


class UsageSummaryResponse(BaseModel):
    """Conversation-level token cost and cache hit rate statistics."""

    conversation_id: str
    total_calls: int
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    cache_hit_rate: float
    estimated_cost: float
    by_role: list[RoleUsageItem]


class WrongQuestionItem(BaseModel):
    """Wrong or partial question record for the review notebook."""

    question_id: str
    quiz_set_id: str
    quiz_set_title: str
    module_id: Optional[str] = None
    module_title: str
    question_type: str
    stem: str
    options: Optional[list[str]] = None
    correct_answer: Any
    user_answer: Optional[Any] = None
    verdict: str
    score: Optional[int] = None
    explanation: Optional[str] = None


class ModuleAccuracyItem(BaseModel):
    """Per-module accuracy and average score statistics."""

    module_title: str
    answered_count: int
    correct_count: int
    accuracy: float
    avg_score: float


class ReviewResponse(BaseModel):
    """Wrong-question notebook and module accuracy statistics."""

    conversation_id: str
    wrong_questions: list[WrongQuestionItem]
    module_stats: list[ModuleAccuracyItem]


class WeaknessModuleResponse(BaseModel):
    """Weakness summary for a single knowledge module."""

    module_id: Optional[str] = None
    module_title: str
    answered_count: int
    correct_count: int
    accuracy: float
    avg_score: float
    mastery_level: Literal["untested", "weak", "moderate", "mastered"]
    recommended_weight: float
    mastery_score: Optional[float] = None
    priority_score: float = 0.0
    consecutive_wrong: int = 0
    recommended_share: float = 0.0
    top_missed_points: list[str] = Field(default_factory=list)


class WeaknessProfileResponse(BaseModel):
    """Conversation-level personal weakness profile."""

    conversation_id: str
    total_answered: int
    recommended_buckets: dict[str, int] = Field(default_factory=dict)
    modules: list[WeaknessModuleResponse]
