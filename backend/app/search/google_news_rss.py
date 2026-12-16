"""Google News RSS client. Free, needs no API key, and gives reliable publish dates."""
import asyncio
import calendar
import os
import re
import ssl
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urlencode

import feedparser
import httpx

from app.schemas import MonitoringWindow, RawArticle
from app.search.utils import SearchError, domain_of

RSS_URL = "https://news.google.com/rss/search"
WHEN = {MonitoringWindow.DAY: "1d", MonitoringWindow.WEEK: "7d", MonitoringWindow.MONTH: "30d"}
USER_AGENT = "Mozilla/5.0 (compatible; CompetitorWatch/1.0)"


def _make_http_client(timeout: float, proxy: str | None = None) -> httpx.AsyncClient:
    """Create a fresh RSS session with default certificate verification and proxy support."""
    return httpx.AsyncClient(
        verify=ssl.create_default_context(),
        timeout=timeout,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
        proxy=proxy or os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None,
    )


async def fetch_google_news_rss(
    query: str,
    timeout: float = 15.0,
    retries: int = 2,
    client: httpx.AsyncClient | None = None,
    proxy: str | None = None,
) -> httpx.Response:
    """Fetch a Google News feed, retrying transient TLS/connection failures once."""
    params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    url = f"{RSS_URL}?{urlencode(params)}"
    retryable_errors = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, ssl.SSLError)

    for attempt in range(1, max(1, retries) + 1):
        try:
            if client is not None:
                response = await client.get(url, headers={"User-Agent": USER_AGENT})
            else:
                # Open a new session per attempt so a failed TLS or keep-alive
                # connection is not reused on retry.
                async with _make_http_client(timeout, proxy=proxy) as session:
                    response = await session.get(url)
            response.raise_for_status()
            return response
        except retryable_errors as exc:
            if attempt >= max(1, retries):
                if isinstance(exc, httpx.ConnectError) and not (proxy or os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")):
                    message = "Google News RSS connection failed; configure HTTPS_PROXY in backend/.env or allow outbound HTTPS."
                else:
                    message = f"Google News RSS network error ({type(exc).__name__})."
                raise SearchError(message) from exc
            await asyncio.sleep(2)
        except httpx.HTTPStatusError as exc:
            raise SearchError(f"Google News RSS returned HTTP {exc.response.status_code}.") from exc

    raise SearchError("Google News RSS request failed.")


class GoogleNewsRSS:
    name = "google_news_rss"

    def __init__(self, timeout: float = 15.0, max_results: int = 5,
                 client: httpx.AsyncClient | None = None, proxy: str | None = None):
        self._timeout = timeout
        self._max_results = max(1, max_results)
        self._client = client
        self._proxy = proxy

    async def search(self, company: str, query: str, window: MonitoringWindow,
                     topic: str = "news") -> list[RawArticle]:
        resp = await fetch_google_news_rss(
            f"{query} when:{WHEN[window]}",
            timeout=self._timeout,
            client=self._client,
            proxy=self._proxy,
        )

        feed = feedparser.parse(resp.content)   # we download with httpx (timeouts!) and let feedparser only parse
        articles = []
        for entry in feed.entries:
            title, link = (entry.get("title") or "").strip(), entry.get("link")
            if not title or not link:
                continue
            publisher = (entry.get("source") or {}).get("title", "")
            if publisher and title.endswith(f" - {publisher}"):
                title = title[: -len(f" - {publisher}")]          # "Headline - Reuters" -> "Headline"
            published = None
            if entry.get("published_parsed"):
                published = datetime.fromtimestamp(calendar.timegm(entry.published_parsed), tz=timezone.utc)
            source_href = (entry.get("source") or {}).get("href", "")
            raw_snippet = entry.get("summary", "") or ""
            snippet = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw_snippet))).strip()
            articles.append(RawArticle(
                company=company, title=title, url=link, snippet=snippet,
                source=domain_of(source_href) if source_href else publisher,
                published_at=published,
            ))
        return articles[:self._max_results]
