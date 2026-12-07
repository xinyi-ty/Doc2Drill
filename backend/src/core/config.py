"""Unified configuration loader for config.yaml (project settings) and .env (model secrets)."""

import os
from functools import lru_cache
from pathlib import Path
from typing import Optional

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, Field, model_validator

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class AppConfig(BaseModel):
    """HTTP server and CORS configuration."""

    name: str = "DOC2Drill"
    backend_host: str = "127.0.0.1"
    backend_port: int = 8000
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )


class DatabaseConfig(BaseModel):
    """SQLite database configuration."""

    sqlite_path: str = "backend/data/doc2drill.db"

    def resolve_path(self, root: Path = PROJECT_ROOT) -> Path:
        """Resolve sqlite_path relative to the project root."""
        p = Path(self.sqlite_path)
        return p if p.is_absolute() else root / p


class DocumentsConfig(BaseModel):
    """Document upload and chunking constraints."""

    max_conversation_chars: int = 250_000
    allowed_extensions: list[str] = Field(
        default_factory=lambda: [".txt", ".md", ".pdf", ".docx", ".pptx"]
    )
    chunk_size_chars: int = 4000
    chunk_overlap_chars: int = 300
    max_concurrent_summaries: int = 4
    ocr_max_concurrency: int = 4
    ocr_per_image_timeout_sec: float = 8.0
    ocr_total_budget_sec: float = 30.0
    ocr_min_image_side_px: int = 64


class QuizGenerationConfig(BaseModel):
    """Batch quiz generation and deduplication settings."""

    min_questions: int = 1
    max_questions: int = 200
    batch_size: int = 8
    max_concurrent_batches: int = 3
    batch_max_retries: int = 2
    batch_retry_base_delay_sec: float = 2.0
    dedup_similarity_threshold: float = 0.78
    max_gap_fill_rounds: int = 2
    enable_reviewer: bool = True
    max_review_revisions: int = 2


class LLMRuntimeConfig(BaseModel):
    """Non-secret LLM runtime parameters."""

    request_timeout_sec: float = 120.0
    structured_max_retries: int = 2
    qa_temperature: float = 0.3
    structured_temperature: float = 0.2
    grading_temperature: float = 0.1
    compact_trigger_history_tokens: int = 8000
    compact_keep_recent_tokens: int = 2500
    compact_max_total_tokens: int = 48000
    chat_max_tool_rounds: int = 6
    chat_tool_result_max_chars: int = 12000


class GradingWorkerConfig(BaseModel):
    """Background grading worker parameters."""

    poll_interval_sec: float = 1.0
    worker_concurrency: int = 3
    max_auto_retries: int = 3
    retry_base_delay_sec: float = 2.0
    enable_tool_lookup: bool = True
    max_tool_rounds: int = 2


class ExportConfig(BaseModel):
    """Markdown export settings."""

    local_dir: str = "exports"

    def resolve_dir(self, root: Path = PROJECT_ROOT) -> Path:
        """Resolve local_dir relative to the project root."""
        p = Path(self.local_dir)
        return p if p.is_absolute() else root / p


class PricingConfig(BaseModel):
    """Estimated token pricing (per 1M tokens)."""

    default_input_per_1m: float = 1.0
    default_cached_input_per_1m: float = 0.1
    default_output_per_1m: float = 2.0
    models: dict[str, dict[str, float]] = Field(default_factory=dict)


class AdaptiveRecommendationConfig(BaseModel):
    """EWMA knowledge tracing and 60/25/15 adaptive allocation settings."""

    ewma_alpha: float = Field(default=0.45, gt=0.0, le=1.0)
    decay_beta: float = Field(default=0.25, ge=0.0, le=1.0)
    decay_half_life_days: float = Field(default=7.0, gt=0.0)
    exploit_ratio: float = Field(default=0.60, ge=0.0, le=1.0)
    explore_ratio: float = Field(default=0.25, ge=0.0, le=1.0)
    review_ratio: float = Field(default=0.15, ge=0.0, le=1.0)
    weak_threshold: float = Field(default=0.55, gt=0.0, lt=1.0)
    mastered_threshold: float = Field(default=0.80, gt=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_thresholds_and_ratios(self) -> "AdaptiveRecommendationConfig":
        """Ensure mastery thresholds are ordered and bucket ratios sum positively."""
        if self.weak_threshold >= self.mastered_threshold:
            raise ValueError("weak_threshold must be strictly less than mastered_threshold")
        if self.exploit_ratio + self.explore_ratio + self.review_ratio <= 0.0:
            raise ValueError("exploit_ratio + explore_ratio + review_ratio must be > 0")
        return self


class ProjectConfig(BaseModel):
    """Top-level configuration loaded from config.yaml."""

    app: AppConfig = Field(default_factory=AppConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    documents: DocumentsConfig = Field(default_factory=DocumentsConfig)
    quiz_generation: QuizGenerationConfig = Field(default_factory=QuizGenerationConfig)
    llm: LLMRuntimeConfig = Field(default_factory=LLMRuntimeConfig)
    grading_worker: GradingWorkerConfig = Field(default_factory=GradingWorkerConfig)
    export: ExportConfig = Field(default_factory=ExportConfig)
    pricing: PricingConfig = Field(default_factory=PricingConfig)
    adaptive_recommendation: AdaptiveRecommendationConfig = Field(
        default_factory=AdaptiveRecommendationConfig
    )


class ModelEnvConfig(BaseModel):
    """Model connection values loaded from .env and process environment."""

    base_url: str
    api_key: str
    default_model: str
    agent1_model: Optional[str] = None
    agent2_model: Optional[str] = None
    agent3_model: Optional[str] = None


@lru_cache(maxsize=1)
def get_project_config() -> ProjectConfig:
    """Load and cache project configuration from root config.yaml."""
    config_file = PROJECT_ROOT / "config.yaml"
    if not config_file.exists():
        return ProjectConfig()
    raw = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    return ProjectConfig.model_validate(raw)


def _read_env_value(key: str, file_values: dict[str, Optional[str]]) -> str:
    val = os.environ.get(key)
    if val is not None and val.strip():
        return val.strip()
    file_val = file_values.get(key)
    return file_val.strip() if file_val else ""


def get_model_env_config() -> ModelEnvConfig:
    """Read model connection settings from environment variables and root .env."""
    env_file = PROJECT_ROOT / ".env"
    file_values = dotenv_values(env_file) if env_file.exists() else {}
    return ModelEnvConfig(
        base_url=_read_env_value("LLM_BASE_URL", file_values)
        or "https://api.openai.com/v1",
        api_key=_read_env_value("LLM_API_KEY", file_values),
        default_model=_read_env_value("LLM_DEFAULT_MODEL", file_values),
        agent1_model=_read_env_value("LLM_AGENT1_MODEL", file_values) or None,
        agent2_model=_read_env_value("LLM_AGENT2_MODEL", file_values) or None,
        agent3_model=_read_env_value("LLM_AGENT3_MODEL", file_values) or None,
    )
