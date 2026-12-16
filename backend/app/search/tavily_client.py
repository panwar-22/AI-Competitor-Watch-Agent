"""Tavily web-search API client (https://tavily.com)."""
import asyncio
import os
from collections.abc import Awaitable, Callable

import httpx
from pydantic import SecretStr

from app.schemas import MonitoringWindow, RawArticle
from app.search.utils import SearchError, domain_of, parse_date

TAVILY_URL = "https://api.tavily.com/search"
TIME_RANGE = {MonitoringWindow.DAY: "day", MonitoringWindow.WEEK: "week", MonitoringWindow.MONTH: "month"}


def _make_http_client(timeout: float = 30.0, proxy: str | None = None) -> httpx.AsyncClient:
    """Create a fresh, bounded async session with optional proxy support."""
    transport = httpx.AsyncHTTPTransport(
        retries=0,
        proxy=proxy or os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or None,
    )
    return httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
    )


async def tavily_search_with_retry(
    send_request: Callable[[], Awaitable[httpx.Response]],
    max_attempts: int = 2,
) -> httpx.Response:
    """Retry Tavily transport failures and transient HTTP responses with backoff."""
    retryable_errors = (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.ReadTimeout,
        httpx.RemoteProtocolError,
    )
    last_error: SearchError | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            response = await send_request()
        except retryable_errors as exc:
            last_error = SearchError(
                "Tavily connection failed; configure HTTPS_PROXY in backend/.env "
                f"or allow outbound HTTPS ({type(exc).__name__})."
            )
            if attempt == max_attempts:
                raise last_error from exc
        else:
            if response.status_code < 500 and response.status_code != 429:
                return response
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                if not retry_after or attempt == max_attempts:
                    raise SearchError("Tavily rate limit reached; retry after the provider quota resets.")
                try:
                    delay = min(8.0, max(0.0, float(retry_after)))
                except ValueError:
                    delay = 2.0
                last_error = SearchError("Tavily rate limit reached.")
                await asyncio.sleep(delay)
                continue
            last_error = SearchError(f"Tavily returned HTTP {response.status_code}.")
            if attempt == max_attempts:
                raise last_error

        await asyncio.sleep(0.5 * attempt)

    raise last_error or SearchError("Tavily request failed.")


class TavilyClient:
    name = "tavily"

    def __init__(self, api_key: SecretStr, max_results: int = 5, timeout: float = 30.0,
                 client: httpx.AsyncClient | None = None, proxy: str | None = None):
        self._key = api_key
        self._max_results = max_results
        self._timeout = timeout
        self._client = client          # tests inject a fake client here
        self._proxy = proxy

    async def search(self, company: str, query: str, window: MonitoringWindow,
                     topic: str = "news") -> list[RawArticle]:
        payload = {
            "query": query,
            "topic": topic,                       # "news" = recent news; "general" = blogs, company sites, job pages
            "time_range": TIME_RANGE[window],     # Tavily itself limits results to the window
            "max_results": self._max_results,
            "search_depth": "basic",              # "basic" costs 1 credit per search
        }
        headers = {"Authorization": f"Bearer {self._key.get_secret_value()}"}

        async def send_request() -> httpx.Response:
            # Each retry gets a new client and transport so a stale pooled
            # connection cannot poison subsequent attempts.
            if self._client is not None:
                return await self._client.post(TAVILY_URL, headers=headers, json=payload)
            async with _make_http_client(self._timeout, proxy=self._proxy) as client:
                return await client.post(TAVILY_URL, headers=headers, json=payload)

        resp = await tavily_search_with_retry(send_request)

        if resp.status_code in (401, 403):
            raise SearchError("Tavily rejected the API key. Check TAVILY_API_KEY in your .env file.")
        if resp.status_code != 200:
            raise SearchError(f"Tavily returned HTTP {resp.status_code}.")

        articles = []
        for item in resp.json().get("results", []):
            url, title = item.get("url"), (item.get("title") or "").strip()
            if not url or not title:
                continue
            articles.append(RawArticle(
                company=company, title=title, url=url,
                snippet=(item.get("content") or "").strip(),
                source=domain_of(url),
                published_at=parse_date(item.get("published_date")),
                search_score=item.get("score") if isinstance(item.get("score"), (int, float)) else None,
            ))
        return articles
