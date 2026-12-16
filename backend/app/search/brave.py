"""Brave News Search client using the same interface as the active search service."""
import httpx
from pydantic import SecretStr

from app.schemas import MonitoringWindow, RawArticle
from app.search.utils import SearchError, domain_of, parse_date, request_with_retry

BRAVE_URL = "https://api.search.brave.com/res/v1/news/search"
FRESHNESS = {
    MonitoringWindow.DAY: "pd",
    MonitoringWindow.WEEK: "pw",
    MonitoringWindow.MONTH: "pm",
}


class BraveSearch:
    name = "brave"

    def __init__(self, api_key: SecretStr, max_results: int = 5,
                 timeout: float = 15.0, client: httpx.AsyncClient | None = None,
                 proxy: str | None = None):
        self._key = api_key
        self._max_results = max_results
        self._timeout = timeout
        self._client = client
        self._proxy = proxy

    async def search(self, company: str, query: str, window: MonitoringWindow,
                     topic: str = "news") -> list[RawArticle]:
        params = {
            "q": query,
            "count": min(self._max_results, 20),
            "freshness": FRESHNESS[window],
        }
        headers = {
            "X-Subscription-Token": self._key.get_secret_value(),
            "Accept": "application/json",
        }

        if self._client is not None:
            response = await request_with_retry(
                self._client, "GET", BRAVE_URL, params=params, headers=headers
            )
            return self._articles(response, company)

        async with httpx.AsyncClient(timeout=self._timeout, proxy=self._proxy) as client:
            response = await request_with_retry(
                client, "GET", BRAVE_URL, params=params, headers=headers
            )
            return self._articles(response, company)

    @staticmethod
    def _articles(response: httpx.Response, company: str) -> list[RawArticle]:
        if response.status_code in (401, 403):
            raise SearchError("Brave rejected the API key. Check BRAVE_API_KEY in your .env file.")
        if response.status_code != 200:
            raise SearchError(f"Brave returned HTTP {response.status_code}.")

        articles = []
        for item in response.json().get("results", []):
            url = item.get("url")
            title = (item.get("title") or "").strip()
            if not url or not title:
                continue
            articles.append(RawArticle(
                company=company,
                title=title,
                url=url,
                snippet=(item.get("description") or "").strip(),
                source=domain_of(url),
                published_at=parse_date(item.get("page_age")),
            ))
        return articles
