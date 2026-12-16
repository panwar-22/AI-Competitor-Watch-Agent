"""Gemini-backed structured article analysis with injectable client/settings."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import re
import threading
import time

from google import genai
from google.genai.errors import APIError
from google.genai import types

from app.ai.prompts import SYSTEM_PROMPT, build_analysis_prompt
from app.ai.parser import parse_analysis_response
from app.config import Settings, get_settings
from app.schemas import ArticleAnalysis, MonitoringWindow
from app.search.utils import is_recent

logger = logging.getLogger(__name__)

MAX_RETRIES = 2
MAX_RATE_LIMIT_RETRIES = 1
MAX_RETRY_DELAY_SECONDS = 60.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_request_slot_lock = threading.Lock()
_next_request_at = 0.0


class GeminiRateLimitError(RuntimeError):
    code = 429


def _retry_delay(error: APIError, retry_number: int) -> float:
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    retry_after = headers.get("Retry-After") if headers else None
    if retry_after:
        try:
            delay = float(retry_after)
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(retry_after)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = 2 ** (retry_number - 1)
    else:
        match = re.search(r"retry(?:\s+in|Delay)[^0-9]{0,24}(\d+(?:\.\d+)?)\s*s", str(error), re.I)
        delay = float(match.group(1)) if match else 2 ** (retry_number - 1)
    return min(MAX_RETRY_DELAY_SECONDS, max(0.0, delay))


def _has_retry_hint(error: APIError) -> bool:
    headers = getattr(getattr(error, "response", None), "headers", None) or {}
    if headers.get("Retry-After"):
        return True
    message = str(error)
    return bool(re.search(r"retry(?:\s+in|Delay)[^0-9]{0,24}\d+(?:\.\d+)?\s*s", message, re.I))


def _wait_for_request_slot(min_interval: float) -> None:
    global _next_request_at
    if min_interval <= 0:
        return
    with _request_slot_lock:
        delay = _next_request_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _next_request_at = time.monotonic() + min_interval


class GeminiAnalyzer:
    def __init__(self, settings: Settings | None = None, client=None):
        self.settings = settings or get_settings()
        key = self.settings.gemini_api_key
        if client is None:
            if not key or not key.get_secret_value():
                raise RuntimeError("Gemini is not configured. Set GEMINI_API_KEY.")
            proxy = self.settings.outbound_proxy_url
            client_args = {"proxy": proxy} if proxy else None
            client = genai.Client(
                api_key=key.get_secret_value(),
                http_options=types.HttpOptions(
                    timeout=int(self.settings.gemini_timeout_seconds * 1000),
                    clientArgs=client_args,
                ),
            )
        self.client = client
        self.model = self.settings.gemini_model
        self._rate_limit_reached = threading.Event()

    @property
    def rate_limit_reached(self) -> bool:
        return self._rate_limit_reached.is_set()

    def analyze(self, article, monitoring_window="7d") -> ArticleAnalysis:
        window = MonitoringWindow(getattr(monitoring_window, "value", monitoring_window))
        if is_recent(article.published_at, window) is not True:
            return ArticleAnalysis(
                is_material=False,
                reason="outside window or undated",
                confidence=1.0,
            )
        if self._rate_limit_reached.is_set():
            raise GeminiRateLimitError("Gemini rate limit reached; remaining article analyses were skipped.")
        prompt = build_analysis_prompt(article, monitoring_window)
        transient_retries = 0
        rate_limit_retries = 0
        try:
            while True:
                _wait_for_request_slot(self.settings.gemini_min_request_interval_seconds)
                if self._rate_limit_reached.is_set():
                    raise GeminiRateLimitError(
                        "Gemini rate limit reached; remaining article analyses were skipped."
                    )
                try:
                    response = self.client.models.generate_content(
                        model=self.model,
                        contents=[SYSTEM_PROMPT, prompt],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            response_schema=ArticleAnalysis,
                            temperature=0.1,
                        ),
                    )
                    break
                except APIError as exc:
                    if exc.code == 429:
                        # Retry a 429 only when the provider gives a reset time. Without
                        # it, this is usually a project quota limit, so fail over locally.
                        if not _has_retry_hint(exc) or rate_limit_retries >= MAX_RATE_LIMIT_RETRIES:
                            self._rate_limit_reached.set()
                            raise GeminiRateLimitError("Gemini quota is exhausted; using local analysis.") from exc
                        rate_limit_retries += 1
                        delay = _retry_delay(exc, rate_limit_retries)
                        logger.warning("Gemini returned HTTP 429; one quota-aware retry in %.1f seconds", delay)
                        time.sleep(delay)
                        continue
                    if exc.code not in RETRYABLE_STATUS_CODES or transient_retries >= MAX_RETRIES:
                        raise
                    transient_retries += 1
                    delay = _retry_delay(exc, transient_retries)
                    logger.warning(
                        "Gemini returned HTTP %d; retrying in %.1f seconds (%d/%d)",
                        exc.code,
                        delay,
                        transient_retries,
                        MAX_RETRIES,
                    )
                    time.sleep(delay)
                    continue
                break
            text = getattr(response, "text", None)
            if not text:
                raise ValueError("Gemini returned an empty response")
            result = parse_analysis_response(text)
            if result.is_material:
                expected_date = article.published_at.date().isoformat()
                if result.source_date not in (None, expected_date):
                    raise ValueError("Gemini source_date does not match the article publication date")
                result = result.model_copy(update={"source_date": expected_date})
            return result
        except Exception as exc:
            # Avoid repeating full SDK tracebacks (which can include request details) for every hit.
            logger.error("Gemini article analysis failed (%s)", type(exc).__name__)
            raise
