"""
Main FastAPI application entry point.
"""

import asyncio
import os
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from app.api.v1 import router as api_v1_router
from app.api.v1.auth import router as auth_router
from app.api.v1.admin import router as admin_router
from fastapi.middleware.cors import CORSMiddleware
from app.core.middleware.rate_limit import rate_limit_middleware
from app.core.middleware.logging import logging_middleware
from app.core.middleware.security_headers import security_headers_middleware
from app.core.config import settings
from app.services.resource_processing import reset_interrupted
from app.services.ta_question_service import delete_old_questions
from app.services.deadline_reminders import reminder_loop
import logging

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # M2: a file left PROCESSING by the last run was interrupted; it becomes FAILED so the teacher can retry it.
    reset_interrupted()
    # TA question log: questions older than TA_LOG_RETENTION_DAYS (180) are deleted.
    delete_old_questions()
    # Deadline reminders: checked every REMINDER_CHECK_MINUTES while the server runs
    # (not during the test suite, and off when the setting is 0).
    reminders = None
    if settings.REMINDER_CHECK_MINUTES > 0 and os.getenv("TESTING") != "true":
        reminders = asyncio.create_task(reminder_loop())
    yield
    if reminders is not None:
        reminders.cancel()
        with suppress(asyncio.CancelledError):
            await reminders


# Create FastAPI application
app = FastAPI(
    title="Trustworthy TA Agent",
    version="1.0.0",
    description="AI-powered educational support system with trustworthiness mechanisms",
    lifespan=lifespan,
)

app.middleware("http")(rate_limit_middleware)
app.middleware("http")(logging_middleware)
app.middleware("http")(security_headers_middleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_URL],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ============================================================
# Include Routers
# ============================================================

# Option 1: Use the combined router (Recommended)
# This includes all routes from auth, users, admin, etc.
app.include_router(api_v1_router, prefix="/api/v1")

# Option 2: Individual routers (Alternative)
# app.include_router(auth_router, prefix="/api/v1")

# ============================================================
# Health Check Endpoints
# ============================================================

@app.get("/")
async def root():
    """Root endpoint - API information."""
    return {
        "message": "Welcome to Trustworthy TA Agent API",
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/health"
    }


@app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "healthy"}

app.include_router(admin_router, prefix="/api/v1")

# Serves uploaded profile pictures at /uploads/avatars/<file>.
_UPLOADS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "uploads")
os.makedirs(_UPLOADS_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=_UPLOADS_DIR), name="uploads")