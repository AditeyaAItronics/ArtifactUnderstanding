from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
MIN_SESSION_SECRET_LENGTH = 32


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables (and `.env` in development)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: Literal["development", "test", "production"] = "development"
    database_url: str | None = None
    db_connect_timeout_seconds: float = 5.0
    static_dir: Path = DEFAULT_STATIC_DIR

    # Google sign-in. Sign-in is disabled (503) until all three are set.
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    session_secret: SecretStr | None = None
    # Origin the browser uses; the OAuth redirect URI is built from it.
    public_base_url: str = "http://localhost:8000"
    session_max_age_days: int = 7

    # Uploads
    max_upload_mb: int = 10
    max_documents_per_user: int = 200
    max_document_chars: int = 1_000_000

    # AI analysis (Google ADK + Groq). Analysis is disabled until GROQ_API_KEY is set;
    # uploads still work and wait as `pending`, then run on the next start with a key.
    groq_api_key: SecretStr | None = None
    groq_model: str = "groq/openai/gpt-oss-120b"
    analysis_concurrency: int = 2
    # Characters of text per model call. ~24k chars is ~6k tokens, which fits Groq's
    # free-tier tokens-per-minute limit; raise it on paid tiers for fewer calls.
    analysis_text_budget_chars: int = 24_000
    analysis_max_attempts: int = 3
    # Per-user limits (0 turns one off). They keep one user from using up the shared AI quota.
    rate_limit_uploads_per_hour: int = 30
    rate_limit_reanalyze_per_hour: int = 20
    rate_limit_chats_per_minute: int = 10
    # Chat: earlier messages sent with each question (10 questions and answers).
    chat_history_messages: int = 20

    @property
    def auth_configured(self) -> bool:
        return bool(
            self.google_client_id
            and self.google_client_secret
            and self.session_secret
            and len(self.session_secret.get_secret_value()) >= MIN_SESSION_SECRET_LENGTH
        )

    @property
    def secure_cookies(self) -> bool:
        return self.public_base_url.startswith("https://")

    @property
    def google_redirect_uri(self) -> str:
        return self.public_base_url.rstrip("/") + "/api/auth/google/callback"


def async_database_url(url: str) -> str:
    """Railway provides `postgresql://...`; SQLAlchemy's async engine needs the asyncpg driver."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url.removeprefix(prefix)
    return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
