"""Document request and response schemas."""

from typing import Literal

from pydantic import BaseModel, Field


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
