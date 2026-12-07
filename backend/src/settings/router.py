"""Settings router exposing read-only status from .env and config.yaml."""

from fastapi import APIRouter, HTTPException
from loguru import logger

from src.core.config import get_model_env_config, get_project_config
from src.core.exceptions import Doc2DrillError
from src.settings.schemas import SettingsResponse

router = APIRouter()


def _mask_api_key(api_key: str) -> str:
    """Return a masked preview without exposing the secret key."""
    cleaned = api_key.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:3]}***{cleaned[-4:]}"


@router.get("/settings", response_model=SettingsResponse)
async def get_settings() -> SettingsResponse:
    """Retrieve current LLM configuration status from .env and config.yaml."""
    try:
        env_cfg = get_model_env_config()
        proj_cfg = get_project_config()
        return SettingsResponse(
            base_url=env_cfg.base_url,
            default_model=env_cfg.default_model,
            agent1_model=env_cfg.agent1_model,
            agent2_model=env_cfg.agent2_model,
            agent3_model=env_cfg.agent3_model,
            has_api_key=bool(env_cfg.api_key),
            api_key_preview=_mask_api_key(env_cfg.api_key),
            max_conversation_chars=proj_cfg.documents.max_conversation_chars,
        )
    except HTTPException:
        raise
    except Doc2DrillError:
        raise
    except Exception as exc:
        logger.exception(f"Failed to read settings: {exc}")
        raise HTTPException(status_code=500, detail="读取设置失败")
