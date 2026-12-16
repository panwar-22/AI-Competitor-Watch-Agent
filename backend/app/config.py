
"""Central settings for AI Competitor Watch Agent."""

from functools import lru_cache
import os
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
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

    # LLM settings
    # Gemini is the only provider currently implemented by app.ai.analyzer.
    llm_provider: Literal["gemini"] = "gemini"

    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_min_request_interval_seconds: float = Field(default=10.0, ge=1.0)
    gemini_timeout_seconds: float = Field(default=45.0, ge=5.0, le=120.0)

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
        key = self.gemini_api_key
        return bool(key and key.get_secret_value())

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
    return Settings()
