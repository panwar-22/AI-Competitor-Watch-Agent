
"""Resolve article URLs to their final publisher URLs."""

import logging
from urllib.parse import parse_qs, urlparse, unquote

import httpx

from app.search.utils import request_with_retry

logger = logging.getLogger(__name__)

TIMEOUT = 15.0


def _extract_google_news_url(url: str) -> str:
    """
    Extract the original article URL from common Google News
    redirect URL formats when the URL is directly encoded.
    """

    try:
        parsed = urlparse(url)

        if "news.google.com" not in parsed.netloc:
            return url

        params = parse_qs(parsed.query)

        # Some Google News links contain an encoded article URL.
        for key in ("url", "q"):
            values = params.get(key)
            if values:
                candidate = unquote(values[0])

                if candidate.startswith(("https://", "http://")):
                    return candidate

        return url

    except (ValueError, TypeError):
        return url


async def resolve_url(
    url: str,
    client: httpx.AsyncClient | None = None
) -> str:
    """
    Resolve a URL to its final destination.

    Returns the original URL if resolution fails.
    """

    if not url:
        return url

    original_url = url
    candidate_url = _extract_google_news_url(url)

    if candidate_url != original_url:
        return candidate_url

    # Publisher URLs are already resolved. Avoid an extra full-page GET before
    # extraction; only follow redirect URLs that need resolution.
    if candidate_url == original_url and "news.google.com" not in urlparse(url).netloc:
        return original_url

    try:
        if client is not None:
            response = await request_with_retry(
                client,
                "GET",
                candidate_url,
                follow_redirects=True,
                attempts=1,
            )
        else:
            async with httpx.AsyncClient(
                timeout=TIMEOUT,
                follow_redirects=True
            ) as session:

                response = await request_with_retry(
                    session,
                    "GET",
                    candidate_url,
                    attempts=1,
                )

        response.raise_for_status()

        final_url = str(response.url)

        return final_url

    except Exception as exc:
        logger.warning(
            "URL resolution failed for %s: %s",
            urlparse(original_url).netloc or "unknown host",
            type(exc).__name__
        )

        return original_url
