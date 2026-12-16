"""Phase 2 tests. They use FAKE HTTP responses (no internet, no API credits)."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.schemas import Category, MonitoringWindow, RawArticle, WatchRequest
from app.search import utils
from app.search import google_news_rss
from app.search.google_news_rss import GoogleNewsRSS
from app.search.brave import BraveSearch
from app.search.queries import build_queries
from app.search.service import collect
from app.search.tavily_client import TavilyClient, tavily_search_with_retry
from app.search.utils import SearchError, is_recent, parse_date

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
FIVE = ["Stripe", "Adyen", "Block", "PayPal", "Wise"]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(utils, "BACKOFF_SECONDS", 0)

    async def skip_async_backoff(_seconds):
        pass

    monkeypatch.setattr("app.search.tavily_client.asyncio.sleep", skip_async_backoff)


def run(coro):
    return asyncio.run(coro)


def fake_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


# ---------- dates ----------
def test_parse_date_formats():
    assert parse_date("Mon, 14 Dec 2026 10:00:00 GMT") == datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
    assert parse_date("2026-12-14T10:00:00Z") == datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
    assert parse_date("2026-12-14") == datetime(2026, 12, 14, tzinfo=timezone.utc)
    assert parse_date("yesterday-ish") is None
    assert parse_date(None) is None


def test_is_recent():
    assert is_recent(NOW - timedelta(hours=5), MonitoringWindow.DAY, NOW) is True
    assert is_recent(NOW - timedelta(days=3), MonitoringWindow.DAY, NOW) is False
    assert is_recent(None, MonitoringWindow.DAY, NOW) is None


# ---------- queries ----------
def test_queries_use_one_search_per_company_and_include_focus_areas():
    base = build_queries("Stripe", [])
    assert len(base) == 1 and base[0][0] == "news"
    assert "latest business news" in base[0][1]
    extra = build_queries("Stripe", [Category.PRICING, Category.HIRING])
    assert len(extra) == 1
    assert "pricing" in extra[0][1].lower()


# ---------- Tavily ----------
def test_tavily_parses_results_and_sends_key_in_header():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"results": [
            {"title": "Stripe launches X", "url": "https://www.example.com/a", "content": "Stripe did X",
             "published_date": "Mon, 14 Dec 2026 10:00:00 GMT"},
            {"title": "", "url": "https://bad.example", "content": "no title -> skipped"},
        ]})

    client = TavilyClient(SecretStr("tvly-test"), client=fake_client(handler))
    arts = run(client.search("Stripe", "Stripe news", MonitoringWindow.WEEK, "news"))
    assert seen["auth"] == "Bearer tvly-test"
    assert seen["body"]["time_range"] == "week" and seen["body"]["topic"] == "news"
    assert len(arts) == 1 and arts[0].source == "example.com"
    assert arts[0].published_at == datetime(2026, 12, 14, 10, tzinfo=timezone.utc)


def test_tavily_bad_key_gives_friendly_error():
    client = TavilyClient(SecretStr("nope"), client=fake_client(lambda r: httpx.Response(401)))
    with pytest.raises(SearchError, match="TAVILY_API_KEY"):
        run(client.search("Stripe", "q", MonitoringWindow.DAY))


def test_retry_on_429_then_success(monkeypatch):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return (
            httpx.Response(429, headers={"Retry-After": "0"})
            if calls["n"] == 1
            else httpx.Response(200, json={"results": []})
        )

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr("app.search.tavily_client.asyncio.sleep", no_sleep)
    client = TavilyClient(SecretStr("k"), client=fake_client(handler))
    assert run(client.search("Stripe", "q", MonitoringWindow.DAY)) == []
    assert calls["n"] == 2


def test_tavily_retries_connect_error_with_exponential_async_backoff(monkeypatch):
    calls = {"n": 0}
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    async def send_request():
        calls["n"] += 1
        if calls["n"] < 2:
            raise httpx.ConnectError("connection reset")
        return httpx.Response(200, json={"results": []})

    monkeypatch.setattr("app.search.tavily_client.asyncio.sleep", fake_sleep)
    response = run(tavily_search_with_retry(send_request))

    assert response.status_code == 200
    assert calls["n"] == 2
    assert delays == [0.5]


def test_tavily_connection_failure_has_proxy_guidance():
    calls = 0

    async def send_request():
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("connection refused")

    with pytest.raises(SearchError, match="configure HTTPS_PROXY.*allow outbound HTTPS"):
        run(tavily_search_with_retry(send_request, max_attempts=1))
    assert calls == 1


def test_gives_up_after_retries():
    client = TavilyClient(SecretStr("k"), client=fake_client(lambda r: httpx.Response(500)))
    with pytest.raises(SearchError):
        run(client.search("Stripe", "q", MonitoringWindow.DAY))


def test_tavily_session_disables_nested_transport_retries_and_uses_proxy(monkeypatch):
    from app.search import tavily_client

    seen = {}

    def fake_transport(**kwargs):
        seen["transport"] = kwargs
        return object()

    def fake_async_client(**kwargs):
        seen["client"] = kwargs
        return object()

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    monkeypatch.setattr(tavily_client.httpx, "AsyncHTTPTransport", fake_transport)
    monkeypatch.setattr(tavily_client.httpx, "AsyncClient", fake_async_client)

    tavily_client._make_http_client(30.0)

    assert seen["transport"] == {"retries": 0, "proxy": "http://proxy.example:8080"}
    timeout = seen["client"]["timeout"]
    assert timeout.read == 30.0 and timeout.connect == 5.0


def test_brave_parses_news_and_service_uses_selected_provider():
    seen = {}

    def handler(request):
        seen["token"] = request.headers["x-subscription-token"]
        seen["freshness"] = request.url.params["freshness"]
        return httpx.Response(200, json={"results": [{
            "title": "Stripe expands its payments partnership",
            "url": "https://news.example.com/story",
            "description": "Stripe announced a partnership.",
            "page_age": "2026-12-14T10:00:00Z",
        }]})

    client = fake_client(handler)
    provider = BraveSearch(SecretStr("brave-test"), client=client)
    articles = run(provider.search("Stripe", '"Stripe" latest news', MonitoringWindow.WEEK))
    assert seen == {"token": "brave-test", "freshness": "pw"}
    assert articles[0].source == "news.example.com"
    assert articles[0].published_at == datetime(2026, 12, 14, 10, tzinfo=timezone.utc)

    from app.search.service import _build_providers
    from app.config import Settings
    settings = Settings(search_provider="brave", brave_api_key=SecretStr("brave-test"))
    providers, errors = _build_providers(settings)
    assert [provider.name for provider in providers] == ["brave", "google_news_rss"]
    assert errors == []


def test_google_news_rss_can_run_without_search_api_key():
    from app.search.service import _build_providers
    from app.config import Settings

    settings = Settings(search_provider="google_news_rss", _env_file=None)
    providers, errors = _build_providers(settings)
    assert [provider.name for provider in providers] == ["google_news_rss"]
    assert settings.search_ready is True
    assert errors == []


def test_google_news_rss_does_not_run_paid_providers_as_extra_searches():
    from app.search.service import _build_providers
    from app.config import Settings

    settings = Settings(search_provider="google_news_rss", tavily_api_key=SecretStr("tvly-test"))
    providers, errors = _build_providers(settings)
    assert [provider.name for provider in providers] == ["google_news_rss"]
    assert errors == []


@pytest.mark.parametrize("provider_name", ["brave", "tavily", "google_news_rss"])
def test_zero_hit_stat_is_present_for_every_search_provider(provider_name):
    class EmptyProvider:
        name = provider_name

        async def search(self, *_args):
            return []

    request = WatchRequest(companies=FIVE)
    settings = Settings(_env_file=None, max_concurrency=1)
    result = run(collect(request, settings=settings, providers=[EmptyProvider()], now=NOW))

    assert result.stats["zero_hit"] == result.stats["searches"] > 0


def test_generic_http_retry_does_not_repeat_rate_limited_publisher_requests():
    calls = 0

    def handler(_request):
        nonlocal calls
        calls += 1
        return httpx.Response(429)

    async def request():
        async with fake_client(handler) as client:
            return await utils.request_with_retry(client, "GET", "https://example.com/story")

    response = run(request())

    assert response.status_code == 429
    assert calls == 1


# ---------- Google News RSS ----------
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Adyen signs airline - The Paypers</title>
<link>https://news.google.com/rss/articles/abc</link>
<description>Adyen announced a new partnership with an airline.</description>
<pubDate>Mon, 14 Dec 2026 09:00:00 GMT</pubDate>
<source url="https://thepaypers.com">The Paypers</source></item>
</channel></rss>"""


def test_rss_parsing_strips_publisher_and_reads_date():
    client = GoogleNewsRSS(client=fake_client(lambda r: httpx.Response(200, content=RSS.encode())))
    arts = run(client.search("Adyen", '"Adyen"', MonitoringWindow.WEEK))
    assert arts[0].title == "Adyen signs airline"
    assert arts[0].source == "thepaypers.com"
    assert "Adyen announced a new partnership" in arts[0].snippet
    assert arts[0].published_at == datetime(2026, 12, 14, 9, tzinfo=timezone.utc)


def test_rss_sends_browser_user_agent():
    seen = {}

    def handler(request):
        seen["user_agent"] = request.headers["user-agent"]
        return httpx.Response(200, content=RSS.encode())

    client = GoogleNewsRSS(client=fake_client(handler))
    run(client.search("Adyen", '"Adyen"', MonitoringWindow.WEEK))
    assert seen["user_agent"] == "Mozilla/5.0 (compatible; CompetitorWatch/1.0)"


def test_rss_retries_connection_failure_once(monkeypatch):
    calls = {"n": 0}

    async def fake_sleep(seconds):
        assert seconds == 2

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("connection reset", request=request)
        return httpx.Response(200, content=RSS.encode())

    monkeypatch.setattr(google_news_rss.asyncio, "sleep", fake_sleep)
    client = GoogleNewsRSS(client=fake_client(handler))
    articles = run(client.search("Adyen", '"Adyen"', MonitoringWindow.WEEK))

    assert len(articles) == 1
    assert calls["n"] == 2


def test_rss_result_limit_is_applied():
    many_items = RSS.replace("</channel>", RSS[RSS.index("<item>"):RSS.index("</channel>")].replace("/abc", "/def") + "</channel>")
    client = GoogleNewsRSS(max_results=1, client=fake_client(lambda r: httpx.Response(200, content=many_items.encode())))
    articles = run(client.search("Adyen", '"Adyen"', MonitoringWindow.WEEK))
    assert len(articles) == 1


# ---------- service ----------
class FakeProvider:
    def __init__(self, name, items=None, fail=False):
        self.name, self.items, self.fail = name, items or [], fail

    async def search(self, company, query, window, topic="news"):
        if self.fail:
            raise SearchError("boom")
        return [a for a in self.items if a.company == company]


def art(company, title, days_ago, url):
    when = None if days_ago is None else NOW - timedelta(days=days_ago)
    return RawArticle(company=company, title=title, url=url, source="x.com", published_at=when)


def test_service_filters_and_survives_failures():
    good = FakeProvider("rss", [
        art("Stripe", "Stripe launches thing", 1, "https://x.com/1"),     # kept
        art("Stripe", "Stripe old news", 20, "https://x.com/2"),          # too old for 7d
        art("Stripe", "Random unrelated story", 1, "https://x.com/3"),    # doesn't mention Stripe
        art("Stripe", "Stripe undated page", None, "https://x.com/4"),    # kept, flagged undated
    ])
    broken = FakeProvider("tavily", fail=True)
    req = WatchRequest(companies=FIVE, window="7d")
    result = run(collect(req, providers=[broken, good], now=NOW))
    assert [a.url for a in result.articles] == ["https://x.com/1"]
    assert result.stats["too_old"] == 1
    assert result.stats["not_mentioning_company"] == 1
    assert result.stats["undated_kept"] == 1
    assert result.stats["limit_excluded"] == 1
    assert result.stats["kept"] == 1
    assert any("tavily / Stripe: SearchError: boom" in e for e in result.errors)  # provider failure remains visible


def test_service_limits_enrichment_to_one_recent_distinct_article_per_company(monkeypatch):
    async def resolve_url(url, _client):
        return url

    async def extract_article(_url, _client):
        return None

    monkeypatch.setattr("app.search.service.resolve_url", resolve_url)
    monkeypatch.setattr("app.search.service.extract_article", extract_article)
    stories = [
        ("Stripe announces beta product", 1),
        ("Stripe raises market guidance", 2),
        ("Stripe names chief financial officer", 3),
        ("Stripe signs retailer partnership", 4),
    ]
    provider = FakeProvider("rss", [
        RawArticle(
            company="Stripe",
            title=title,
            url=f"https://example.com/{days_ago}",
            source="example.com",
            published_at=NOW - timedelta(days=days_ago),
        )
        for title, days_ago in stories
    ])

    result = run(collect(
        WatchRequest(companies=FIVE, window="30d"),
        settings=Settings(max_articles_per_company=2),
        providers=[provider],
        now=NOW,
    ))

    assert [article.url for article in result.articles] == ["https://example.com/1"]
    assert result.stats["limit_excluded"] == 3
    assert result.stats["kept"] == 1

