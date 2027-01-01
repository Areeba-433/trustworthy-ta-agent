"""
Application configuration using Pydantic Settings.
Loads environment variables from .env file.
"""

import os
from pydantic_settings import BaseSettings
from pydantic import ConfigDict
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    model_config = ConfigDict(extra="ignore")
    
    # Database
    DATABASE_URL: str = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/trustworthy_ta")
    # Environment
    DEBUG: bool = os.getenv("DEBUG", "True").lower() == "true"
    # Security
    # Falls back to legacy SECRET_KEY name so an existing .env keeps working.
    JWT_SECRET_KEY: str = os.getenv("JWT_SECRET_KEY") or os.getenv("SECRET_KEY") or "dev-secret-key-change-in-production"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", 30))
    REFRESH_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("REFRESH_TOKEN_EXPIRE_MINUTES", 43200))
    ALGORITHM: str = os.getenv("ALGORITHM", "HS256")
    
    # Remember Me Settings
    REMEMBER_ME_ACCESS_EXPIRE_MINUTES: int = int(os.getenv("REMEMBER_ME_ACCESS_EXPIRE_MINUTES", 10080))
    REMEMBER_ME_REFRESH_EXPIRE_MINUTES: int = int(os.getenv("REMEMBER_ME_REFRESH_EXPIRE_MINUTES", 43200))
    
    # ⬇️ ADD THIS LINE ⬇️
    SESSION_INACTIVITY_MINUTES: int = int(os.getenv("SESSION_INACTIVITY_MINUTES", 30))
    
    # Frontend
    FRONTEND_URL: str = os.getenv("FRONTEND_URL", "http://localhost:5173")
    
    # Email (SMTP)
    SMTP_HOST: str = os.getenv("SMTP_HOST", "localhost")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", 1025))
    SMTP_USERNAME: str = os.getenv("SMTP_USERNAME", "")
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")

    # CAPTCHA (Cloudflare Turnstile) - leave unset to disable enforcement
    # locally; set a real secret from the Turnstile dashboard for prod.
    TURNSTILE_SECRET_KEY: str = os.getenv("TURNSTILE_SECRET_KEY", "")

    # Rate limiting: trust the X-Forwarded-For header only when the app runs behind our
    # own reverse proxy (nginx etc.). Off by default, because a client can write any
    # address into that header and so dodge the per-IP limits.
    TRUST_PROXY_HEADERS: bool = os.getenv("TRUST_PROXY_HEADERS", "false").lower() == "true"

    # TA question log: students' questions and answers are kept this many days,
    # then deleted at server start.
    TA_LOG_RETENTION_DAYS: int = int(os.getenv("TA_LOG_RETENTION_DAYS", 180))

    # Deadline reminders: each enrolled student is emailed once, this many hours before
    # a deadline. The server checks every REMINDER_CHECK_MINUTES (0 turns the check off).
    DEADLINE_REMINDER_HOURS: int = int(os.getenv("DEADLINE_REMINDER_HOURS", 24))
    REMINDER_CHECK_MINUTES: int = int(os.getenv("REMINDER_CHECK_MINUTES", 10))
    # Dates in emails are shown in this time zone; the database keeps UTC.
    APP_TIMEZONE: str = os.getenv("APP_TIMEZONE", "Asia/Karachi")
    # The agent reads each new or edited announcement and, if it names a deadline,
    # adds it (with its reminder) by itself. "false" turns this off.
    DEADLINE_DETECTION: bool = os.getenv("DEADLINE_DETECTION", "true").lower() == "true"
    # Ingestion
    INGESTION_DATA_DIR: str = os.getenv("INGESTION_DATA_DIR", "data/ingestion")
    INGESTION_MAX_FILE_MB: int = int(os.getenv("INGESTION_MAX_FILE_MB", 50))
    # Course files uploaded by teachers. Relative to the folder the server runs from (backend/).
    UPLOADS_DIR: str = os.getenv("UPLOADS_DIR", "data/uploads")
    # Audio has its own, larger limit: lecture recordings are long (WAV is about 10 MB per minute).
    AUDIO_MAX_FILE_MB: int = int(os.getenv("AUDIO_MAX_FILE_MB", 300))
    # Display formulas in PDFs: "mathpix" reads them with Mathpix (keys below, from .env only); "off" keeps the
    # PDF's own text. Off unless set, so nothing changes for anyone without keys.
    FORMULA_OCR: str = os.getenv("FORMULA_OCR", "off")
    MATHPIX_APP_ID: str = os.getenv("MATHPIX_APP_ID", "")
    MATHPIX_APP_KEY: str = os.getenv("MATHPIX_APP_KEY", "")
    # Retrieval and generation: local models only, so no course material leaves the machine.
    CHROMA_DIR: str = os.getenv("CHROMA_DIR", "data/chroma")
    OLLAMA_URL: str = os.getenv("OLLAMA_URL", "http://localhost:11434")
    OLLAMA_MODEL: str = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
    OLLAMA_NUM_CTX: int = int(os.getenv("OLLAMA_NUM_CTX", 8192))    # tokens the model reads: prompt + answer
    OLLAMA_THINK: bool = os.getenv("OLLAMA_THINK", "false").lower() == "true"
    # The model backend: "ollama" (local, the default - no course material leaves the machine) or "api" (an
    # OpenAI-compatible service such as OpenAI or Groq - faster, but material is sent to it; turn on only where
    # that is allowed). The key lives in .env only, never in the code or the repo.
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "ollama")
    API_BASE_URL: str = os.getenv("API_BASE_URL", "https://api.openai.com/v1")
    API_MODEL: str = os.getenv("API_MODEL", "gpt-4o-mini")
    API_KEY: str = os.getenv("API_KEY", "")

# Create a single instance of settings
settings = Settings()

_DEFAULT_JWT_KEY = "dev-secret-key-change-in-production"
if settings.JWT_SECRET_KEY == _DEFAULT_JWT_KEY:
    if not settings.DEBUG:
        raise RuntimeError(
            "JWT_SECRET_KEY is not set (or still on the placeholder value). "
            "Refusing to start with DEBUG=False and the default signing key."
        )
    import warnings
    warnings.warn(
        "JWT_SECRET_KEY not set - using the built-in dev default. "
        "Set JWT_SECRET_KEY in your .env before this leaves your machine.",
        stacklevel=2,
    )