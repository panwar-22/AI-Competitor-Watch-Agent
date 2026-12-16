import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

from app.pipeline import run_watch
from app.schemas import ArticleAnalysis, Importance, Category, RawArticle, WatchRequest
from app.search.service import CollectionResult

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
        code = 429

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

    assert result.updates == []
    assert len(result.review_articles) == 1
    assert "rate-limited" in result.summary[0]


def test_rate_limit_skips_queued_articles_without_counting_each_as_provider_error(monkeypatch):
    from app.ai.analyzer import GeminiRateLimitError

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
                raise type("QuotaError", (RuntimeError,), {"code": 429})("quota exceeded")
            raise GeminiRateLimitError("already rate limited")

    async def fake_collect(*args, **kwargs):
        return CollectionResult(articles=articles, errors=[], stats={"fetched": len(articles)})

    monkeypatch.setattr("app.pipeline.collect", fake_collect)
    result = asyncio.run(run_watch(
        WatchRequest(companies=FIVE), analyzer=CircuitBreakerAnalyzer(),
        settings=SimpleNamespace(max_concurrency=1),
        now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc),
    ))

    assert len(result.errors) == 1
    assert "HTTP 429" in result.errors[0]
    assert len(result.review_articles) == len(FIVE)
    assert sum("Analysis skipped after Gemini rate limit" in item.reason for item in result.review_articles) == len(FIVE) - 1
