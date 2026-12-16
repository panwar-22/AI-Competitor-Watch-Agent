import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from app.pipeline import run_watch
from app.schemas import ArticleAnalysis, Importance, Category, RawArticle, WatchRequest
from app.search.service import CollectionResult
from app.ui_messages import rate_limit_banner

FIVE = ["Stripe", "Adyen", "Block", "PayPal", "Wise"]


class FakeAnalyzer:
    def analyze(self, article, window):
        return ArticleAnalysis(is_material=True, reason="A concrete product launch", category=Category.PRODUCT,
            significance=Importance.HIGH, significance_why="Adds a new capability", update="Launches a new merchant analytics product.", confidence=0.91)


def test_pipeline_builds_company_report_and_flags_undated(monkeypatch):
    dated = RawArticle(company="Stripe", title="Stripe launches merchant analytics", url="https://stripe.com/news/a",
        source="stripe.com", published_at=datetime(2026, 12, 14, tzinfo=timezone.utc))
    undated = RawArticle(company="Adyen", title="Adyen announces payment product", url="https://adyen.com/news/b",
        source="adyen.com")
    async def fake_collect(*args, **kwargs):
        return CollectionResult(articles=[dated, undated], errors=[], stats={"fetched": 2})
    monkeypatch.setattr("app.pipeline.collect", fake_collect)
    result = asyncio.run(run_watch(WatchRequest(companies=FIVE), analyzer=FakeAnalyzer(),
        settings=SimpleNamespace(max_concurrency=2), now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc)))
    assert len(result.updates) == 1
    assert len(result.review_articles) == 1
    assert result.review_articles[0].reason == "outside window or undated; manual review recommended."
    assert result.report["Stripe"][0].startswith("[Product; High; 2026-12-14]")
    assert "https://stripe.com/news/a" in result.report["Stripe"][0]
    assert all(len(line.split()) <= 25 for lines in result.report.values() for line in lines)


def test_low_confidence_material_is_reviewed_not_reported(monkeypatch):
    class WeakAnalyzer:
        def analyze(self, article, window):
            return ArticleAnalysis(is_material=True, reason="Possible launch", category=Category.PRODUCT,
                significance=Importance.MEDIUM, significance_why="Could add a product capability",
                update="Launches a new payment feature.", confidence=0.4)

    dated = RawArticle(company="Stripe", title="Stripe launches feature", url="https://x.com/weak",
        source="x.com", published_at=datetime(2026, 12, 14, tzinfo=timezone.utc))

    async def fake_collect(*args, **kwargs):
        return CollectionResult(articles=[dated], errors=[], stats={"fetched": 1})

    monkeypatch.setattr("app.pipeline.collect", fake_collect)
    result = asyncio.run(run_watch(WatchRequest(companies=FIVE), analyzer=WeakAnalyzer(),
        settings=SimpleNamespace(max_concurrency=1), now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc)))

    assert result.updates == []
    assert len(result.review_articles) == 1
    assert "confidence 0.40" in result.review_articles[0].reason


def test_empty_collection_returns_empty_company_sections(monkeypatch):
    async def fake_collect(*args, **kwargs):
        return CollectionResult(articles=[], errors=[], stats={"fetched": 0})
    monkeypatch.setattr("app.pipeline.collect", fake_collect)
    result = asyncio.run(run_watch(WatchRequest(companies=FIVE), analyzer=FakeAnalyzer()))
    assert result.updates == [] and result.review_articles == []
    assert result.summary == ["No material updates met the confidence threshold in this window."]
    assert list(result.report) == FIVE


def test_rate_limited_analysis_returns_actionable_summary_and_review_queue(monkeypatch):
    class RateLimitError(RuntimeError):
        status_code = 429

    class RateLimitedAnalyzer:
        def analyze(self, article, window):
            raise RateLimitError("quota exceeded")

    dated = RawArticle(
        company="Stripe",
        title="Stripe launches a merchant service",
        url="https://stripe.com/news/a",
        source="stripe.com",
        published_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
    )

    async def fake_collect(*args, **kwargs):
        return CollectionResult(articles=[dated], errors=[], stats={"fetched": 1})

    monkeypatch.setattr("app.pipeline.collect", fake_collect)
    result = asyncio.run(run_watch(
        WatchRequest(companies=FIVE),
        analyzer=RateLimitedAnalyzer(),
        settings=SimpleNamespace(max_concurrency=1),
        now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc),
    ))

    assert len(result.updates) == 1
    assert len(result.review_articles) == 1
    assert "Groq rate-limited" in result.review_articles[0].reason
    assert result.stats["rate_limited"] == 1
    assert "provider or analysis errors" not in " ".join(result.summary)
    assert "gemini" not in json.dumps(result.model_dump(mode="json")).lower()


def test_rate_limit_skips_queued_articles_without_counting_each_as_provider_error(monkeypatch):
    articles = [
        RawArticle(company=name, title=f"{name} announces an update",
                   url=f"https://{name.lower()}.com/news", source=f"{name.lower()}.com",
                   published_at=datetime(2026, 12, 14, tzinfo=timezone.utc))
        for name in FIVE
    ]

    class CircuitBreakerAnalyzer:
        def __init__(self):
            self.calls = 0

        def analyze(self, article, window):
            self.calls += 1
            if self.calls == 1:
                raise type("QuotaError", (RuntimeError,), {"status_code": 429})("quota exceeded")
            raise RuntimeError("already rate limited")

    async def fake_collect(*args, **kwargs):
        return CollectionResult(articles=articles, errors=[], stats={"fetched": len(articles)})

    monkeypatch.setattr("app.pipeline.collect", fake_collect)
    analyzer = CircuitBreakerAnalyzer()
    result = asyncio.run(run_watch(
        WatchRequest(companies=FIVE), analyzer=analyzer,
        settings=SimpleNamespace(max_concurrency=1),
        now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc),
    ))

    assert result.errors == []
    assert len(result.review_articles) == len(FIVE)
    assert analyzer.calls == 1
    assert result.stats["requests_attempted"] == 1
    banner = rate_limit_banner({"rate_limited": True, "provider_display_name": "Groq",
        "requests_attempted": 1, "last_error_status": 429, "local_analysis_count": 5})
    assert banner == "Groq rate-limited after 1 attempted request(s) (status 429); 5 candidates analyzed locally, held for review."
    assert "gemini" not in json.dumps(result.model_dump(mode="json")).lower()


def test_unauthorized_analysis_is_routed_to_review_queue(monkeypatch):
    import groq
    import httpx

    article = RawArticle(
        company="Stripe",
        title="Stripe launches a merchant service",
        url="https://stripe.com/news/a",
        source="stripe.com",
        published_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
    )

    class UnauthorizedAnalyzer:
        def analyze(self, _article, _window):
            response = httpx.Response(
                401,
                request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
            )
            raise groq.AuthenticationError("unauthorized", response=response, body=None)

    async def fake_collect(*args, **kwargs):
        return CollectionResult(articles=[article], errors=[], stats={"fetched": 1})

    monkeypatch.setattr("app.pipeline.collect", fake_collect)
    result = asyncio.run(run_watch(
        WatchRequest(companies=FIVE),
        analyzer=UnauthorizedAnalyzer(),
        settings=SimpleNamespace(max_concurrency=1),
        now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc),
    ))

    assert any(item.company == "Stripe" for item in result.review_articles)
    assert result.errors and "HTTP 401" in result.errors[0]
    assert any("HTTP 401" in item.reason for item in result.review_articles)
    assert result.stats["rate_limited"] == 0
    assert "gemini" not in json.dumps(result.model_dump(mode="json")).lower()


def test_not_found_error_is_normal_error_and_queued_with_status(monkeypatch):
    import groq
    import httpx

    article = RawArticle(company="Stripe", title="Stripe launches a service", url="https://stripe.com/a",
        source="stripe.com", published_at=datetime(2026, 12, 14, tzinfo=timezone.utc))

    class MissingModelAnalyzer:
        def analyze(self, _article, _window):
            response = httpx.Response(404, text="model was not found",
                request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"))
            raise groq.NotFoundError("not found", response=response, body="model was not found")

    async def fake_collect(*args, **kwargs):
        return CollectionResult(articles=[article], errors=[], stats={"fetched": 1})

    monkeypatch.setattr("app.pipeline.collect", fake_collect)
    result = asyncio.run(run_watch(WatchRequest(companies=FIVE), analyzer=MissingModelAnalyzer(),
        settings=SimpleNamespace(max_concurrency=1),
        now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc)))

    assert result.stats["rate_limited"] == 0
    assert any("HTTP 404" in item.reason and "model was not found" in item.reason for item in result.review_articles)
    assert "gemini" not in json.dumps(result.model_dump(mode="json")).lower()


def test_successful_run_uses_executive_summary_without_fallback(monkeypatch):
    article = RawArticle(company="Stripe", title="Stripe launches a service", url="https://stripe.com/a",
        source="stripe.com", published_at=datetime(2026, 12, 14, tzinfo=timezone.utc))

    class SuccessfulAnalyzer(FakeAnalyzer):
        client = object()
        settings = SimpleNamespace(groq_model="test")

    async def fake_collect(*args, **kwargs):
        return CollectionResult(articles=[article], errors=[], stats={"fetched": 1})

    monkeypatch.setattr("app.pipeline.collect", fake_collect)
    monkeypatch.setattr("app.pipeline.generate_executive_summary", lambda **kwargs: ["Executive summary from model."])
    result = asyncio.run(run_watch(WatchRequest(companies=FIVE), analyzer=SuccessfulAnalyzer(),
        settings=SimpleNamespace(max_concurrency=1),
        now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc)))

    assert result.summary == ["Executive summary from model."]
    assert result.stats["rate_limited"] == 0 and result.stats["fallback_used"] == 0
    assert "gemini" not in json.dumps(result.model_dump(mode="json")).lower()
