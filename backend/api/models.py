"""Pydantic request and response schemas for the DOC2Drill API."""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator


class SettingsResponse(BaseModel):
    """Read-only LLM and project configuration status returned to the frontend."""

    base_url: str
    default_model: str
    agent1_model: Optional[str] = None
    agent2_model: Optional[str] = None
    agent3_model: Optional[str] = None
    has_api_key: bool
    api_key_preview: str
    max_conversation_chars: int


class ConversationResponse(BaseModel):
    """Conversation summary item."""

    id: str
    title: str
    planning_status: Literal["idle", "planning", "ready", "failed"] = "idle"
    planning_error: Optional[str] = None
    created_at: str
    updated_at: str


class CreateConversationRequest(BaseModel):
    """Request to create a new conversation."""

    title: Optional[str] = Field(None, description="可选初始标题")


class UpdateConversationRequest(BaseModel):
    """Request to rename a conversation."""

    title: str = Field(..., min_length=1, max_length=120)


class BatchDeleteDocumentsRequest(BaseModel):
    """Delete multiple source documents in a single request."""

    doc_ids: list[str] = Field(..., min_length=1)


class DocumentResponse(BaseModel):
    """Uploaded source document metadata."""

    id: str
    conversation_id: str
    filename: str
    doc_role: Literal["study_material", "reference_bank"] = "study_material"
    char_count: int
    created_at: str


class DocumentContentResponse(DocumentResponse):
    """Source document metadata with full extracted text content."""

    content_text: str


class KnowledgeModuleResponse(BaseModel):
    """Knowledge module planned by Agent 1."""

    id: str
    conversation_id: str
    title: str
    summary: str
    source_doc_ids: list[str]
    source_chunk_ids: list[str] = Field(default_factory=list)
    sort_order: int
    created_at: str


class ReferenceProfileResponse(BaseModel):
    """Extracted style and covered topics for uploaded reference banks."""

    style_summary: str
    covered_topics: list[str]
    updated_at: str


class ToolTraceStepResponse(BaseModel):
    """Single persisted tool call trace step shown above an assistant reply."""

    id: str
    tool: str
    label: str
    detail: str = ""
    summary: str = ""
    ok: bool = True
    latency_ms: int = 0


class MessageResponse(BaseModel):
    """Single chat message in a conversation."""

    id: str
    conversation_id: str
    role: Literal["user", "assistant"]
    content: str
    message_type: Literal["text", "quiz_card"]
    quiz_set_id: Optional[str] = None
    image_urls: list[str] = Field(default_factory=list)
    tool_trace: list[ToolTraceStepResponse] = Field(default_factory=list)
    created_at: str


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
    status: Literal["generating", "ready", "partial_failed", "failed"]
    error_message: Optional[str] = None
    created_at: str


class ContextUsageResponse(BaseModel):
    """Estimated QA context window usage and compaction state for a conversation."""

    used_tokens: int = 0
    max_tokens: int = 8000
    usage_ratio: float = 0.0
    uncompacted_messages: int = 0
    has_summary: bool = False
    context_summary: str = ""
    compacted_this_turn: bool = False


class ConversationDetailResponse(BaseModel):
    """Full workspace snapshot for a single conversation."""

    conversation: ConversationResponse
    documents: list[DocumentResponse]
    total_char_count: int
    modules: list[KnowledgeModuleResponse]
    reference_profile: Optional[ReferenceProfileResponse] = None
    messages: list[MessageResponse]
    quiz_sets: list[QuizSetSummaryResponse]
    context_usage: Optional[ContextUsageResponse] = None


class ChatMessageRequest(BaseModel):
    """User chat input payload."""

    message: str = Field("", max_length=4000)
    images: list[str] = Field(
        default_factory=list,
        max_length=4,
        description="可选 Base64 Data URL 图片列表（最多 4 张）",
    )

    @model_validator(mode="after")
    def validate_non_empty(self) -> "ChatMessageRequest":
        """Require either non-empty message text or at least one image."""
        if not self.message.strip() and not self.images:
            raise ValueError("消息内容和图片不能同时为空")
        return self


class ChatMessageResponse(BaseModel):
    """Response after processing a chat turn."""

    user_message: MessageResponse
    assistant_message: MessageResponse
    modules: list[KnowledgeModuleResponse]
    documents: list[DocumentResponse]
    planning_status: Literal["idle", "planning", "ready", "failed"] = "idle"
    reference_profile: Optional[ReferenceProfileResponse] = None
    quiz_set: Optional[QuizSetSummaryResponse] = None
    context_usage: Optional[ContextUsageResponse] = None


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
    top_missed_points: list[str] = Field(default_factory=list)


class WeaknessProfileResponse(BaseModel):
    """Conversation-level personal weakness profile."""

    conversation_id: str
    total_answered: int
    modules: list[WeaknessModuleResponse]
