"""Chat message, tool trace, and context compaction schemas."""

from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

from src.documents.schemas import DocumentResponse
from src.planning.schemas import KnowledgeModuleResponse, ReferenceProfileResponse
from src.quiz.schemas import QuizSetSummaryResponse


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


class ContextUsageResponse(BaseModel):
    """Estimated QA context window usage and compaction state for a conversation."""

    used_tokens: int = 0
    max_tokens: int = 8000
    usage_ratio: float = 0.0
    uncompacted_messages: int = 0
    has_summary: bool = False
    context_summary: str = ""
    compacted_this_turn: bool = False


class ChatMessageRequest(BaseModel):
    """User chat input payload."""

    message: str = Field("", max_length=4000)
    images: list[str] = Field(
        default_factory=list,
        max_length=4,
        description="可选 Base64 Data URL 图片列表（最多 4 张）",
    )
    use_weakness_recommendation: bool = Field(
        True,
        description="是否开启按薄弱点自适应推荐出题；关闭时按正常均衡比例出题",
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
