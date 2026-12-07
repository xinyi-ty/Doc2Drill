"""Settings response schemas."""

from typing import Optional

from pydantic import BaseModel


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
