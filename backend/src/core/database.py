"""SQLite database initialization, connection helpers, and startup recovery."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

import aiosqlite
from loguru import logger

from src.core.config import get_project_config
from src.core.exceptions import DatabaseOperationError

_db_path: Path | None = None


def get_db_path() -> Path:
    """Return the active SQLite database path."""
    if _db_path is not None:
        return _db_path
    return get_project_config().database.resolve_path()


def set_db_path(path: Path) -> None:
    """Override the SQLite database path (primarily for tests)."""
    global _db_path
    _db_path = path


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


@asynccontextmanager
async def get_connection() -> AsyncIterator[aiosqlite.Connection]:
    """Open an async SQLite connection with foreign keys enabled."""
    db_file = get_db_path()
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(db_file, timeout=10.0)
    conn.row_factory = aiosqlite.Row
    try:
        await conn.execute("PRAGMA foreign_keys = ON;")
        await conn.execute("PRAGMA busy_timeout = 10000;")
        yield conn
    except aiosqlite.Error as exc:
        raise DatabaseOperationError(f"Database operation failed: {exc}") from exc
    finally:
        await conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    planning_status TEXT NOT NULL DEFAULT 'idle',
    planning_error TEXT,
    planning_version INTEGER NOT NULL DEFAULT 0,
    context_summary TEXT NOT NULL DEFAULT '',
    compacted_upto_msg_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    doc_role TEXT NOT NULL DEFAULT 'study_material',
    content_text TEXT NOT NULL,
    doc_summary TEXT,
    char_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS document_chunks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    heading_path TEXT NOT NULL DEFAULT '',
    content_text TEXT NOT NULL,
    chunk_summary TEXT NOT NULL DEFAULT '',
    char_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS document_images (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    image_index INTEGER NOT NULL,
    mime_type TEXT NOT NULL DEFAULT 'image/png',
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    ocr_text TEXT NOT NULL DEFAULT '',
    ocr_status TEXT NOT NULL DEFAULT 'done',
    context_hint TEXT NOT NULL DEFAULT '',
    vision_description TEXT NOT NULL DEFAULT '',
    image_bytes BLOB NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS reference_profiles (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL UNIQUE,
    style_summary TEXT NOT NULL,
    covered_topics TEXT NOT NULL,
    sample_stems TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS knowledge_modules (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    source_doc_ids TEXT NOT NULL,
    source_chunk_ids TEXT NOT NULL DEFAULT '[]',
    sort_order INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    message_type TEXT NOT NULL DEFAULT 'text',
    quiz_set_id TEXT,
    tool_trace TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS chat_images (
    id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    image_index INTEGER NOT NULL,
    mime_type TEXT NOT NULL DEFAULT 'image/png',
    image_bytes BLOB NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS quiz_sets (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    title TEXT NOT NULL,
    total_count INTEGER NOT NULL,
    completed_batches INTEGER NOT NULL DEFAULT 0,
    total_batches INTEGER NOT NULL DEFAULT 0,
    review_rejected_count INTEGER NOT NULL DEFAULT 0,
    review_discarded_count INTEGER NOT NULL DEFAULT 0,
    style_notes TEXT NOT NULL DEFAULT '',
    is_adaptive INTEGER NOT NULL DEFAULT 0,
    recommendation_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    error_message TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS quiz_review_logs (
    id TEXT PRIMARY KEY,
    quiz_set_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    module_title TEXT NOT NULL,
    revision_round INTEGER NOT NULL DEFAULT 0,
    question_stem TEXT NOT NULL,
    passed INTEGER NOT NULL,
    rejection_reason TEXT,
    action_taken TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (quiz_set_id) REFERENCES quiz_sets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS quiz_batches (
    id TEXT PRIMARY KEY,
    quiz_set_id TEXT NOT NULL,
    module_id TEXT NOT NULL,
    module_title TEXT NOT NULL,
    batch_index INTEGER NOT NULL,
    single_choice_count INTEGER NOT NULL DEFAULT 0,
    multiple_choice_count INTEGER NOT NULL DEFAULT 0,
    fill_blank_count INTEGER NOT NULL DEFAULT 0,
    short_answer_count INTEGER NOT NULL DEFAULT 0,
    focus TEXT NOT NULL DEFAULT '',
    is_gap_fill INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (quiz_set_id) REFERENCES quiz_sets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    quiz_set_id TEXT NOT NULL,
    batch_id TEXT,
    module_id TEXT,
    module_title TEXT NOT NULL,
    question_type TEXT NOT NULL,
    stem TEXT NOT NULL,
    options TEXT,
    correct_answer TEXT NOT NULL,
    answer_hint TEXT NOT NULL,
    rubric_points TEXT,
    source_chunk_ids TEXT NOT NULL DEFAULT '[]',
    sort_order INTEGER NOT NULL,
    FOREIGN KEY (quiz_set_id) REFERENCES quiz_sets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS question_attempts (
    id TEXT PRIMARY KEY,
    question_id TEXT NOT NULL UNIQUE,
    quiz_set_id TEXT NOT NULL,
    user_answer TEXT,
    grading_status TEXT NOT NULL DEFAULT 'unanswered',
    grading_source TEXT NOT NULL DEFAULT 'llm',
    verdict TEXT,
    score INTEGER,
    explanation TEXT,
    hit_points TEXT,
    missed_points TEXT,
    used_tool_lookup INTEGER NOT NULL DEFAULT 0,
    source_citations TEXT,
    error_message TEXT,
    mastery_synced INTEGER NOT NULL DEFAULT 0,
    submitted_at TEXT,
    graded_at TEXT,
    FOREIGN KEY (question_id) REFERENCES questions(id) ON DELETE CASCADE,
    FOREIGN KEY (quiz_set_id) REFERENCES quiz_sets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS grading_jobs (
    id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    retry_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (attempt_id) REFERENCES question_attempts(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS llm_usage_logs (
    id TEXT PRIMARY KEY,
    conversation_id TEXT,
    quiz_set_id TEXT,
    agent_role TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost REAL NOT NULL DEFAULT 0.0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifact_cache (
    cache_type TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    value_text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (cache_type, content_sha256)
);

CREATE TABLE IF NOT EXISTS knowledge_mastery (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    mastery_score REAL NOT NULL DEFAULT 0.5,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    wrong_count INTEGER NOT NULL DEFAULT 0,
    consecutive_wrong INTEGER NOT NULL DEFAULT 0,
    last_verdict TEXT,
    last_tested_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE,
    UNIQUE (conversation_id, target_type, target_id)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_mastery_conv
    ON knowledge_mastery (conversation_id, target_type);
"""


async def _ensure_column(
    conn: aiosqlite.Connection, table: str, column: str, definition: str
) -> None:
    """Safely add a column to an existing SQLite table if missing."""
    cursor = await conn.execute(f"PRAGMA table_info({table})")
    cols = {row["name"] for row in await cursor.fetchall()}
    if column not in cols:
        await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


async def init_db() -> None:
    """Create tables if missing, migrate columns, and recover interrupted tasks."""
    now = utc_now_iso()
    async with get_connection() as conn:
        await conn.execute("PRAGMA journal_mode = WAL;")
        await conn.execute("PRAGMA synchronous = NORMAL;")
        await conn.executescript(SCHEMA_SQL)
        await _ensure_column(
            conn, "conversations", "planning_status", "TEXT NOT NULL DEFAULT 'idle'"
        )
        await _ensure_column(conn, "conversations", "planning_error", "TEXT")
        await _ensure_column(
            conn, "conversations", "planning_version", "INTEGER NOT NULL DEFAULT 0"
        )
        await _ensure_column(
            conn, "conversations", "context_summary", "TEXT NOT NULL DEFAULT ''"
        )
        await _ensure_column(conn, "conversations", "compacted_upto_msg_id", "TEXT")
        await _ensure_column(
            conn, "documents", "doc_role", "TEXT NOT NULL DEFAULT 'study_material'"
        )
        await _ensure_column(conn, "documents", "doc_summary", "TEXT")
        await _ensure_column(
            conn,
            "knowledge_modules",
            "source_chunk_ids",
            "TEXT NOT NULL DEFAULT '[]'",
        )
        await _ensure_column(
            conn, "document_images", "ocr_status", "TEXT NOT NULL DEFAULT 'done'"
        )
        await _ensure_column(
            conn, "quiz_sets", "completed_batches", "INTEGER NOT NULL DEFAULT 0"
        )
        await _ensure_column(
            conn, "quiz_sets", "total_batches", "INTEGER NOT NULL DEFAULT 0"
        )
        await _ensure_column(conn, "questions", "batch_id", "TEXT")
        await _ensure_column(conn, "questions", "rubric_points", "TEXT")
        await _ensure_column(
            conn, "questions", "source_chunk_ids", "TEXT NOT NULL DEFAULT '[]'"
        )
        await _ensure_column(
            conn, "question_attempts", "grading_source", "TEXT NOT NULL DEFAULT 'llm'"
        )
        await _ensure_column(conn, "question_attempts", "hit_points", "TEXT")
        await _ensure_column(conn, "question_attempts", "missed_points", "TEXT")
        await _ensure_column(
            conn, "quiz_sets", "review_rejected_count", "INTEGER NOT NULL DEFAULT 0"
        )
        await _ensure_column(
            conn, "quiz_sets", "review_discarded_count", "INTEGER NOT NULL DEFAULT 0"
        )
        await _ensure_column(
            conn, "question_attempts", "used_tool_lookup", "INTEGER NOT NULL DEFAULT 0"
        )
        await _ensure_column(conn, "question_attempts", "source_citations", "TEXT")
        await _ensure_column(
            conn, "quiz_sets", "style_notes", "TEXT NOT NULL DEFAULT ''"
        )
        await _ensure_column(
            conn, "quiz_sets", "is_adaptive", "INTEGER NOT NULL DEFAULT 0"
        )
        await _ensure_column(
            conn, "quiz_batches", "focus", "TEXT NOT NULL DEFAULT ''"
        )
        await _ensure_column(conn, "messages", "tool_trace", "TEXT")
        await _ensure_column(
            conn, "question_attempts", "mastery_synced", "INTEGER NOT NULL DEFAULT 0"
        )
        await _ensure_column(
            conn, "quiz_sets", "recommendation_note", "TEXT NOT NULL DEFAULT ''"
        )

        # Recover grading jobs interrupted mid-flight on previous shutdown.
        await conn.execute(
            """
            UPDATE grading_jobs
            SET status = 'queued', updated_at = ?
            WHERE status = 'running'
            """,
            (now,),
        )
        await conn.execute(
            """
            UPDATE question_attempts
            SET grading_status = 'queued'
            WHERE grading_status = 'grading'
            """
        )
        # Recover interrupted quiz generation batches for resume.
        await conn.execute(
            """
            UPDATE quiz_batches
            SET status = 'pending', updated_at = ?
            WHERE status = 'running'
            """,
            (now,),
        )
        await conn.execute(
            """
            UPDATE quiz_sets
            SET status = 'partial_failed', error_message = '服务重启中断，可点击继续生成断点续传'
            WHERE status = 'generating'
            """
        )
        await conn.execute(
            """
            UPDATE conversations
            SET planning_status = 'failed', planning_error = '服务重启中断，请点击重新规划'
            WHERE planning_status = 'planning'
            """
        )
        await conn.commit()
    logger.info(f"Database initialized at {get_db_path()}")
