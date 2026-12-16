"""Small shared helpers for the search stage: dates, domains, safe HTTP retries."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

from app.schemas import MonitoringWindow

logger = logging.getLogger(__name__)
BACKOFF_SECONDS = 1.0  # waits 1s, then 2s between retries (tests set this to 0)


class SearchError(Exception):
    """One search call failed. The message is safe to show to users (never contains keys)."""


def parse_date(value) -> datetime | None:
    """Turn the many date formats found on the web into a timezone-aware UTC datetime.
    Returns None if the date is missing or unreadable (we never guess a date)."""
    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        try:
            dt = parsedate_to_datetime(text)                       # "Mon, 14 Dec 2026 10:00:00 GMT"
        except (TypeError, ValueError):
            try:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))  # "2026-12-14T10:00:00Z"
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_recent(published_at: datetime | None, window: MonitoringWindow,
              now: datetime | None = None) -> bool | None:
    """True = inside the window, False = too old, None = date unknown."""
    if published_at is None:
        return None
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now - window.delta <= published_at <= now + timedelta(hours=1)


def domain_of(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


async def request_with_retry(client: httpx.AsyncClient, method: str, url: str,
                             *, attempts: int = 3, **kwargs) -> httpx.Response:
    """Retry on network errors, HTTP 429 (rate limit) and 5xx (server trouble)."""
    last: SearchError = SearchError("request failed")
    for attempt in range(1, attempts + 1):
        try:
            resp = await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            last = SearchError(f"Network error ({type(exc).__name__})")
        else:
            if resp.status_code < 500:
                return resp
            last = SearchError(f"Server answered HTTP {resp.status_code}")
        if attempt < attempts:
            logger.warning("Retrying (%d/%d): %s", attempt, attempts, last)
            await asyncio.sleep(BACKOFF_SECONDS * attempt)
    raise last
