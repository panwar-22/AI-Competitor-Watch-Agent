"""Provider-neutral retry, rate-limit and request-metrics helpers."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from dataclasses import dataclass, field
import logging
import random
import threading
import time
from typing import Callable, TypeVar

T = TypeVar("T")
logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
MAX_TOTAL_WAIT_SECONDS = 15.0
MAX_RATE_LIMIT_RETRIES = 1
MAX_RATE_LIMIT_WAIT_SECONDS = 10.0
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


@dataclass
class RequestMetrics:
    requests_attempted: int = 0
    requests_succeeded: int = 0
    requests_rate_limited: int = 0
    requests_failed: int = 0
    last_error_status: int | None = None
    last_error_code: int | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record_attempt(self) -> None:
        with self._lock:
            self.requests_attempted += 1

    def record_success(self) -> None:
        with self._lock:
            self.requests_succeeded += 1

    def record_error(self, error: Exception) -> bool:
        rate_limited = _is_rate_limit_error(error)
        status = _status_code(error)
        code = getattr(error, "code", None)
        if rate_limited and status is None:
            status = 429
        with self._lock:
            if rate_limited:
                self.requests_rate_limited += 1
            else:
                self.requests_failed += 1
            self.last_error_status = status
            self.last_error_code = code if isinstance(code, int) else status
        return rate_limited

    def snapshot(self) -> dict[str, int | None]:
        with self._lock:
            return {
                "requests_attempted": self.requests_attempted,
                "requests_succeeded": self.requests_succeeded,
                "requests_rate_limited": self.requests_rate_limited,
                "requests_failed": self.requests_failed,
                "last_error_status": self.last_error_status,
                "last_error_code": self.last_error_code,
            }


def _status_code(error: Exception) -> int | None:
    for value in (getattr(error, "status_code", None), getattr(error, "code", None)):
        if isinstance(value, int):
            return value
    response = getattr(error, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def _is_rate_limit_error(error: Exception) -> bool:
    if _status_code(error) == 429:
        return True
    name = type(error).__name__.casefold()
    return any(token in name for token in ("ratelimit", "too many requests", "resourceexhausted"))


def _retry_after_seconds(error: Exception) -> float | None:
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None) or {}
    value = headers.get("Retry-After") if hasattr(headers, "get") else None
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        try:
            retry_at = parsedate_to_datetime(str(value))
        except (TypeError, ValueError, OverflowError):
            return None
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())


def _retry_delay(error: Exception, retry_number: int, total_wait: float, *, rate_limit: bool = False) -> float:
    wait_limit = MAX_RATE_LIMIT_WAIT_SECONDS if rate_limit else MAX_TOTAL_WAIT_SECONDS
    remaining = max(0.0, wait_limit - total_wait)
    if remaining == 0:
        return 0.0
    backoff = min(float(2 ** (retry_number - 1)), remaining)
    retry_after = _retry_after_seconds(error)
    delay = min(max(backoff, retry_after or 0.0), remaining)
    jitter_max = min(delay * 0.25, remaining - delay)
    return delay + random.uniform(0.0, jitter_max)


def _call_with_retries(operation: Callable[[], T], *, model_name: str = "unknown",
                       token_estimate: int = 0, metrics: RequestMetrics | None = None) -> T:
    attempt = 0
    total_wait = 0.0
    while True:
        attempt += 1
        if metrics is not None:
            metrics.record_attempt()
        try:
            result = operation()
            if metrics is not None:
                metrics.record_success()
            logger.info("Gemini request model=%s token_estimate=%d attempt=%d outcome=success", model_name, token_estimate, attempt)
            return result
        except Exception as exc:
            rate_limit = _is_rate_limit_error(exc)
            if metrics is not None:
                metrics.record_error(exc)
            status = _status_code(exc)
            logger.info("Gemini request model=%s token_estimate=%d attempt=%d outcome=%s status=%s",
                        model_name, token_estimate, attempt, "rate_limited" if rate_limit else "failed", status)
            max_attempts = MAX_RATE_LIMIT_RETRIES + 1 if rate_limit else MAX_ATTEMPTS
            if status not in RETRYABLE_STATUS_CODES or attempt >= max_attempts:
                raise
            delay = _retry_delay(exc, attempt, total_wait, rate_limit=rate_limit)
            if delay > 0:
                time.sleep(delay)
                total_wait += delay
