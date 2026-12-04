"""FastAPI application entry point, lifespan, CORS, and global exception handlers."""

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api.grading_worker import grading_worker
from api.routers import chat, conversations, quiz_sets, review, settings
from doc2drill.config import get_project_config
from doc2drill.database import init_db
from doc2drill.exceptions import (
    AuthenticationError,
    ConfigurationError,
    DatabaseOperationError,
    Doc2DrillError,
    ExternalServiceError,
    InvalidInputError,
    NotFoundError,
    RateLimitError,
)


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


app.include_router(settings.router, prefix="/api", tags=["settings"])
app.include_router(conversations.router, prefix="/api", tags=["conversations"])
app.include_router(chat.router, prefix="/api", tags=["chat"])
app.include_router(quiz_sets.router, prefix="/api", tags=["quiz_sets"])
app.include_router(review.router, prefix="/api", tags=["review"])
