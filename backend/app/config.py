"""Central settings for the Gemini + Tavily Competitor Watch agent."""

from functools import lru_cache
import os
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "AI Competitor Watch Agent"
    environment: Literal["development", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    database_url: str = "sqlite:///./competitor_watch.db"
    cors_origins: str = "http://localhost:5173"
    search_max_results: int = 3
    http_timeout: float = 15.0
    max_concurrency: int = 1
    max_articles_per_company: int = Field(default=1, ge=1, le=1)

    @field_validator("max_articles_per_company", mode="before")
    @classmethod
    def enforce_single_article(cls, _value):
        return 1

    # Gemini credentials are optional at startup so the local evidence-based
    # fallback can still run and the UI can display a useful configuration error.
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_max_concurrency: int = Field(default=1, ge=1)
    gemini_max_tokens: int = Field(default=1024, ge=64, le=4096)
    provider_display_name: str = "Gemini"

    https_proxy: SecretStr | None = None

    search_provider: Literal["google_news_rss", "tavily", "brave"] = "tavily"
    tavily_api_key: SecretStr | None = None
    brave_api_key: SecretStr | None = None

    @field_validator(
        "gemini_api_key",
        "tavily_api_key",
        "brave_api_key",
        "https_proxy",
        mode="before",
    )
    @classmethod
    def normalize_empty_optional_keys(cls, value):
        if value is None:
            return None

        if isinstance(value, str) and not value.strip():
            return None

        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def llm_ready(self) -> bool:
        return bool(self.gemini_api_key and self.gemini_api_key.get_secret_value().strip())

    @property
    def llm_provider(self) -> str:
        return "gemini"

    @property
    def search_ready(self) -> bool:
        if self.search_provider == "google_news_rss":
            return True
        key = self.tavily_api_key if self.search_provider == "tavily" else self.brave_api_key
        return bool(key and key.get_secret_value().strip())

    @property
    def outbound_proxy_url(self) -> str | None:
        if self.https_proxy and self.https_proxy.get_secret_value():
            return self.https_proxy.get_secret_value()
        return os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None


@lru_cache
def get_settings() -> Settings:
    return Settings()
