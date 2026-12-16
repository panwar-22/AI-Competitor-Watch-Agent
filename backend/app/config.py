
"""Central settings for AI Competitor Watch Agent."""

from functools import lru_cache
import os
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Resolve from this package, not the process working directory. This
        # prevents the repository-root UI .env from overriding backend settings.
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # Application settings
    app_name: str = "AI Competitor Watch Agent"
    environment: Literal["development", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Database
    database_url: str = "sqlite:///./competitor_watch.db"

    # API settings
    cors_origins: str = "http://localhost:5173"
    search_max_results: int = 3
    http_timeout: float = 15.0
    max_concurrency: int = 1
    max_articles_per_company: int = Field(default=1, ge=1, le=1)

    @field_validator("max_articles_per_company", mode="before")
    @classmethod
    def enforce_single_article(cls, _value):
        # Hard cap even if an old local .env still contains 3.
        return 1

    @field_validator("groq_api_key")
    @classmethod
    def require_nonempty_groq_key(cls, key: SecretStr) -> SecretStr:
        if not key.get_secret_value().strip():
            raise ValueError("GROQ_API_KEY must not be empty")
        return key

    # LLM settings
    groq_api_key: SecretStr
    groq_model: str = "openai/gpt-oss-120b"
    groq_max_concurrency: int = Field(default=2, ge=1)
    groq_max_tokens: int = Field(default=512, ge=64, le=2048)
    provider_display_name: str = "Groq"

    # Optional outbound proxy for restricted backend hosts. Kept secret because
    # proxy URLs may contain credentials.
    https_proxy: SecretStr | None = None

    # Search settings
    search_provider: Literal["google_news_rss", "tavily", "brave"] = "google_news_rss"
    tavily_api_key: SecretStr | None = None
    brave_api_key: SecretStr | None = None

    @property
    def cors_origin_list(self) -> list[str]:
        return [
            origin.strip()
            for origin in self.cors_origins.split(",")
            if origin.strip()
        ]

    @property
    def llm_ready(self) -> bool:
        return bool(self.groq_api_key.get_secret_value())

    @property
    def llm_provider(self) -> str:
        return "groq"

    @property
    def search_ready(self) -> bool:
        if self.search_provider == "google_news_rss":
            return True
        key = (
            self.tavily_api_key
            if self.search_provider == "tavily"
            else self.brave_api_key
        )
        return bool(key and key.get_secret_value())

    @property
    def outbound_proxy_url(self) -> str | None:
        if self.https_proxy and self.https_proxy.get_secret_value():
            return self.https_proxy.get_secret_value()
        return os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    try:
        return Settings()
    except ValidationError as exc:
        if any(error["loc"] == ("groq_api_key",) for error in exc.errors()):
            raise RuntimeError(
                "GROQ_API_KEY is required. Set it in backend/.env or the process environment."
            ) from None
        raise
