"""Knowledge planning and reference profile schemas."""

from pydantic import BaseModel, Field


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
