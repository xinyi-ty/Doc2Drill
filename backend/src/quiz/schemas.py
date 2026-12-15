"""Quiz generation, grading, export, and review log schemas."""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class QuizSetSummaryResponse(BaseModel):
    """Summary of a generated quiz set."""

    id: str
    conversation_id: str
    title: str
    total_count: int
    completed_batches: int = 0
    total_batches: int = 0
    review_rejected_count: int = 0
    review_discarded_count: int = 0
    recommendation_note: str = ""
    status: Literal["generating", "ready", "partial_failed", "failed"]
    error_message: Optional[str] = None
    created_at: str


class RubricPointResponse(BaseModel):
    """Structured scoring rubric item for short-answer questions."""

    point: str
    weight: int


class SourceCitationResponse(BaseModel):
    """Source citation returned when Agent 3 invoked search_source_chunks."""

    filename: str
    heading_path: str = ""
    excerpt: str


class QuestionAttemptResponse(BaseModel):
    """Latest attempt and grading state for a question."""

    id: str
    question_id: str
    user_answer: Optional[Any] = None
    grading_status: Literal["unanswered", "queued", "grading", "graded", "failed"]
    grading_source: Literal["local_rule", "llm"] = "llm"
    verdict: Optional[Literal["correct", "partial", "incorrect"]] = None
    score: Optional[int] = None
    explanation: Optional[str] = None
    hit_points: list[str] = Field(default_factory=list)
    missed_points: list[str] = Field(default_factory=list)
    used_tool_lookup: bool = False
    source_citations: list[SourceCitationResponse] = Field(default_factory=list)
    error_message: Optional[str] = None
    submitted_at: Optional[str] = None
    graded_at: Optional[str] = None


class QuestionDetailResponse(BaseModel):
    """Question item combined with its latest attempt state."""

    id: str
    quiz_set_id: str
    module_id: Optional[str] = None
    module_title: str
    question_type: Literal[
        "single_choice", "multiple_choice", "fill_blank", "short_answer"
    ]
    stem: str
    options: Optional[list[str]] = None
    correct_answer: Any
    answer_hint: str
    rubric_points: Optional[list[RubricPointResponse]] = None
    sort_order: int
    attempt: QuestionAttemptResponse


class QuizSetDetailResponse(BaseModel):
    """Full quiz set payload for the right-side drill panel."""

    quiz_set: QuizSetSummaryResponse
    questions: list[QuestionDetailResponse]


class SubmitAnswerRequest(BaseModel):
    """User answer submission payload."""

    user_answer: Any = Field(..., description="用户作答内容")


class SubmitAnswerResponse(BaseModel):
    """Immediate acknowledgment returned after persisting an answer."""

    question_id: str
    grading_status: Literal["queued", "graded"]
    grading_source: Literal["local_rule", "llm"] = "llm"
    verdict: Optional[Literal["correct", "partial", "incorrect"]] = None
    score: Optional[int] = None
    explanation: Optional[str] = None
    submitted_at: str


class LocalExportResponse(BaseModel):
    """Result after exporting a quiz set Markdown file to local directory."""

    file_path: str
    filename: str
    question_count: int


class QuizReviewLogResponse(BaseModel):
    """Single review/revision log entry from the Generator-Critic loop."""

    id: str
    module_title: str
    revision_round: int
    question_stem: str
    passed: bool
    rejection_reason: Optional[str] = None
    action_taken: str
    created_at: str


class QuizReviewSummaryResponse(BaseModel):
    """Review logs and rejection/discard counts for a quiz set."""

    quiz_set_id: str
    rejected_count: int
    discarded_count: int
    logs: list[QuizReviewLogResponse]


class DirectModuleInput(BaseModel):
    """Module payload provided directly by an external agent (e.g. dsh)."""

    title: str = Field(..., min_length=1, description="知识模块名称")
    summary: str = Field("", description="模块摘要")
    content: str = Field(..., min_length=1, description="模块原文内容")
    single_choice: int = Field(0, ge=0, le=200)
    multiple_choice: int = Field(0, ge=0, le=200)
    fill_blank: int = Field(0, ge=0, le=200)
    short_answer: int = Field(0, ge=0, le=200)
    focus: str = Field("", description="本模块出题侧重点")


class DirectAllocationInput(BaseModel):
    """Existing-module allocation payload for direct quiz dispatch."""

    module_id: str = Field(..., min_length=1, description="已存在的知识模块 ID")
    single_choice: int = Field(0, ge=0, le=200)
    multiple_choice: int = Field(0, ge=0, le=200)
    fill_blank: int = Field(0, ge=0, le=200)
    short_answer: int = Field(0, ge=0, le=200)
    focus: str = Field("", description="本模块出题侧重点")


class DirectDispatchQuizRequest(BaseModel):
    """Direct quiz dispatch payload bypassing Agent 1 LLM planning."""

    title: str = Field(..., min_length=1, description="题集标题")
    style_notes: str = Field("", description="难度或出题风格要求")
    adaptive_mode: bool = Field(False, description="是否按薄弱点自适应重配题量")
    modules: Optional[list[DirectModuleInput]] = None
    allocations: Optional[list[DirectAllocationInput]] = None


class DirectDispatchQuizResponse(BaseModel):
    """Response returned immediately after dispatching async quiz generation."""

    quiz_set_id: str
    conversation_id: str
    title: str
    total_count: int
    total_batches: int
    status: Literal["generating", "ready", "partial_failed", "failed"] = "generating"
    adaptive_mode: bool = False
    recommendation_note: str = ""
    frontend_url: str
