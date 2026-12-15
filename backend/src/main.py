"""FastAPI application entry point, lifespan, CORS, and global exception handlers."""

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.chat.router import router as chat_router
from src.conversations.router import router as conversations_router
from src.core.config import get_project_config
from src.core.database import init_db
from src.core.exceptions import (
    AuthenticationError,
    ConfigurationError,
    DatabaseOperationError,
    Doc2DrillError,
    ExternalServiceError,
    InvalidInputError,
    NotFoundError,
    RateLimitError,
)
from src.quiz.grading_worker import grading_worker
from src.quiz.router import router as quiz_router
from src.review.router import router as review_router
from src.settings.router import router as settings_router


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Initialize SQLite schema and manage the background grading worker."""
    await init_db()
    grading_worker.start()
    try:
        yield
    finally:
        await grading_worker.stop()


app = FastAPI(title="DOC2Drill API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_project_config().app.cors_origins,
    allow_origin_regex=r"^(https?://(localhost|127\.0\.0\.1)(:\d+)?|dsh-app://app)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

EXCEPTION_STATUS_MAP: dict[type[Doc2DrillError], int] = {
    NotFoundError: 404,
    InvalidInputError: 400,
    AuthenticationError: 401,
    ConfigurationError: 422,
    RateLimitError: 429,
    ExternalServiceError: 502,
    DatabaseOperationError: 500,
}


@app.exception_handler(Doc2DrillError)
async def doc2drill_exception_handler(
    _request: Request, exc: Doc2DrillError
) -> JSONResponse:
    """Map typed domain exceptions to HTTP status codes."""
    status_code = EXCEPTION_STATUS_MAP.get(type(exc), 500)
    return JSONResponse(status_code=status_code, content={"detail": str(exc)})


@app.get("/api/health")
async def health_check() -> dict[str, str]:
    """Simple liveness probe."""
    return {"status": "ok"}


app.include_router(settings_router, prefix="/api", tags=["settings"])
app.include_router(conversations_router, prefix="/api", tags=["conversations"])
app.include_router(chat_router, prefix="/api", tags=["chat"])
app.include_router(quiz_router, prefix="/api", tags=["quiz_sets"])
app.include_router(review_router, prefix="/api", tags=["review"])
