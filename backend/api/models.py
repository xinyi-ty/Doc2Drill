"""Pydantic request and response schemas for the DOC2Drill API."""

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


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
    created_at: str
    updated_at: str


class CreateConversationRequest(BaseModel):
    """Request to create a new conversation."""

    title: Optional[str] = Field(None, description="可选初始标题")


class UpdateConversationRequest(BaseModel):
    """Request to rename a conversation."""

    title: str = Field(..., min_length=1, max_length=120)


class DocumentResponse(BaseModel):
    """Uploaded source document metadata."""

    id: str
    conversation_id: str
    filename: str
    doc_role: Literal["study_material", "reference_bank"] = "study_material"
    char_count: int
    created_at: str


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


class MessageResponse(BaseModel):
    """Single chat message in a conversation."""

    id: str
    conversation_id: str
    role: Literal["user", "assistant"]
    content: str
    message_type: Literal["text", "quiz_card"]
    quiz_set_id: Optional[str] = None
    created_at: str


class QuizSetSummaryResponse(BaseModel):
    """Summary of a generated quiz set."""

    id: str
    conversation_id: str
    title: str
    total_count: int
    completed_batches: int = 0
    total_batches: int = 0
    status: Literal["generating", "ready", "partial_failed", "failed"]
    error_message: Optional[str] = None
    created_at: str


class ConversationDetailResponse(BaseModel):
    """Full workspace snapshot for a single conversation."""

    conversation: ConversationResponse
    documents: list[DocumentResponse]
    total_char_count: int
    modules: list[KnowledgeModuleResponse]
    reference_profile: Optional[ReferenceProfileResponse] = None
    messages: list[MessageResponse]
    quiz_sets: list[QuizSetSummaryResponse]


class ChatMessageRequest(BaseModel):
    """User chat input payload."""

    message: str = Field(..., min_length=1, max_length=4000)


class ChatMessageResponse(BaseModel):
    """Response after processing a chat turn."""

    user_message: MessageResponse
    assistant_message: MessageResponse
    modules: list[KnowledgeModuleResponse]
    documents: list[DocumentResponse]
    reference_profile: Optional[ReferenceProfileResponse] = None
    quiz_set: Optional[QuizSetSummaryResponse] = None


class QuestionAttemptResponse(BaseModel):
    """Latest attempt and grading state for a question."""

    id: str
    question_id: str
    user_answer: Optional[Any] = None
    grading_status: Literal["unanswered", "queued", "grading", "graded", "failed"]
    verdict: Optional[Literal["correct", "partial", "incorrect"]] = None
    score: Optional[int] = None
    explanation: Optional[str] = None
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
    grading_status: Literal["queued"]
    submitted_at: str
