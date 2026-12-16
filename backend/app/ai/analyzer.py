"""Gemini-backed structured article analysis with an injectable client."""
import logging
import threading
from typing import Any

from google import genai
from google.genai import types
from pydantic import ValidationError

from app.ai.groq_utils import RequestMetrics, _call_with_retries, _is_rate_limit_error
from app.ai.parser import parse_analysis_response
from app.ai.prompts import SYSTEM_PROMPT, build_analysis_prompt
from app.config import Settings, get_settings
from app.schemas import ArticleAnalysis, MonitoringWindow, RawArticle
from app.search.utils import is_recent

logger = logging.getLogger(__name__)


def _format_validation_error(error: ValidationError) -> str:
    issues = []
    for issue in error.errors():
        field = ".".join(str(part) for part in issue["loc"]) or "response"
        issues.append(f"{field}: {issue['msg']}")
    return "; ".join(issues)


class GeminiAnalyzer:
    def __init__(self, settings: Settings | None = None, client: Any | None = None) -> None:
        self.settings = settings or get_settings()
        if not self.settings.gemini_api_key and client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        self.client = client if client is not None else genai.Client(
            api_key=self.settings.gemini_api_key.get_secret_value()
        )
        self.model = self.settings.gemini_model
        self.provider_name = self.settings.provider_display_name
        self._rate_limit_reached = threading.Event()
        self.request_metrics = RequestMetrics()
        self._request_semaphore = threading.BoundedSemaphore(self.settings.gemini_max_concurrency)

    @property
    def rate_limit_reached(self) -> bool:
        return self._rate_limit_reached.is_set()

    def analyze(self, article: RawArticle, monitoring_window: str | MonitoringWindow = "7d") -> ArticleAnalysis:
        window = MonitoringWindow(getattr(monitoring_window, "value", monitoring_window))
        if is_recent(article.published_at, window) is not True:
            return ArticleAnalysis(is_material=False, reason="outside window or undated", confidence=1.0)
        if self._rate_limit_reached.is_set():
            raise RuntimeError(f"{self.provider_name} rate limit reached; remaining article analyses were skipped.")

        article = article.model_copy(update={"snippet": (article.snippet or "")[:600]})
        prompt = build_analysis_prompt(article, window)
        token_estimate = (len(SYSTEM_PROMPT) + len(prompt)) // 4
        try:
            with self._request_semaphore:
                response = _call_with_retries(
                    lambda: self.client.models.generate_content(
                        model=self.model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=SYSTEM_PROMPT,
                            response_mime_type="application/json",
                            response_json_schema=ArticleAnalysis.model_json_schema(),
                            temperature=0.1,
                            max_output_tokens=self.settings.gemini_max_tokens,
                        ),
                    ),
                    model_name=self.model,
                    token_estimate=token_estimate,
                    metrics=self.request_metrics,
                )
        except Exception as exc:
            if _is_rate_limit_error(exc):
                self._rate_limit_reached.set()
            logger.error("%s article analysis failed (%s)", self.provider_name, type(exc).__name__)
            raise

        text = getattr(response, "text", None)
        if not text:
            raise ValueError(f"{self.provider_name} returned an empty response")
        try:
            result = parse_analysis_response(text)
        except ValidationError as exc:
            raise ValueError(f"{self.provider_name} response validation failed: {_format_validation_error(exc)}") from exc

        if result.is_material:
            expected_date = article.published_at.date().isoformat()
            if result.source_date not in (None, expected_date):
                raise ValueError(f"{self.provider_name} source_date does not match the article publication date")
            result = result.model_copy(update={"source_date": expected_date})
        return result
