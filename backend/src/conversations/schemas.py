"""Conversation CRUD and full workspace detail schemas."""

from typing import Literal, Optional

from pydantic import BaseModel, Field

from src.chat.schemas import ContextUsageResponse, MessageResponse
from src.documents.schemas import DocumentResponse
from src.planning.schemas import KnowledgeModuleResponse, ReferenceProfileResponse
from src.quiz.schemas import QuizSetSummaryResponse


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
