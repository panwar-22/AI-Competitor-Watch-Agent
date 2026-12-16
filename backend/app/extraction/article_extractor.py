
"""Extract readable article content from publisher webpages."""

import logging
from urllib.parse import urlparse

import httpx
import trafilatura

from app.search.utils import request_with_retry

logger = logging.getLogger(__name__)


def _host(url: str) -> str:
    return urlparse(url).netloc or "unknown host"

TIMEOUT = 20.0


async def extract_article(
    url: str,
    client: httpx.AsyncClient | None = None
) -> str | None:
    """
    Fetch a webpage and extract its main article text.

    Returns None if fetching or extraction fails.
    """

    if not url:
        return None

    try:
        if client is not None:
            response = await request_with_retry(
                client, "GET", url,
                follow_redirects=True,
                attempts=1,
            )
            response.raise_for_status()
            html = response.text

        else:
            async with httpx.AsyncClient(
                timeout=TIMEOUT,
                follow_redirects=True
            ) as session:

                response = await request_with_retry(
                    session, "GET", url, attempts=1
                )
                response.raise_for_status()
                html = response.text

        content = trafilatura.extract(
            html,
            include_comments=False,
            include_tables=False
        )
        if not content:
            logger.warning(
                "No article content extracted from %s", _host(url)
            )
            return None

        content = content.strip()

        if len(content) < 500:
            logger.warning(
                "Extracted content is too short (%d characters) from %s",
                len(content),
                _host(url)
            )
            return None

        return content

    except Exception as exc:
        logger.warning(
            "Article extraction failed for %s: %s",
            _host(url),
            type(exc).__name__
        )
        return None
