"""SQLite database initialization, connection helpers, and startup recovery."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

import aiosqlite
from loguru import logger

from doc2drill.config import get_project_config
from doc2drill.exceptions import DatabaseOperationError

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
    conn = await aiosqlite.connect(db_file)
    conn.row_factory = aiosqlite.Row
    try:
        await conn.execute("PRAGMA foreign_keys = ON;")
        yield conn
    except aiosqlite.Error as exc:
        raise DatabaseOperationError(f"Database operation failed: {exc}") from exc
    finally:
        await conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    content_text TEXT NOT NULL,
    char_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS knowledge_modules (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    source_doc_ids TEXT NOT NULL,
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
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS quiz_sets (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    title TEXT NOT NULL,
    total_count INTEGER NOT NULL,
    status TEXT NOT NULL,
    error_message TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    quiz_set_id TEXT NOT NULL,
    module_id TEXT,
    module_title TEXT NOT NULL,
    question_type TEXT NOT NULL,
    stem TEXT NOT NULL,
    options TEXT,
    correct_answer TEXT NOT NULL,
    answer_hint TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    FOREIGN KEY (quiz_set_id) REFERENCES quiz_sets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS question_attempts (
    id TEXT PRIMARY KEY,
    question_id TEXT NOT NULL UNIQUE,
    quiz_set_id TEXT NOT NULL,
    user_answer TEXT,
    grading_status TEXT NOT NULL DEFAULT 'unanswered',
    verdict TEXT,
    score INTEGER,
    explanation TEXT,
    error_message TEXT,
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
"""


async def init_db() -> None:
    """Create tables if missing and recover interrupted background tasks."""
    now = utc_now_iso()
    async with get_connection() as conn:
        await conn.executescript(SCHEMA_SQL)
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
        # Mark interrupted quiz generation as failed so cards do not spin forever.
        await conn.execute(
            """
            UPDATE quiz_sets
            SET status = 'failed', error_message = '服务重启中断，请重新发起出题'
            WHERE status = 'generating'
            """
        )
        await conn.commit()
    logger.info(f"Database initialized at {get_db_path()}")
