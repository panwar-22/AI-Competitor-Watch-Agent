"""Orchestrate collection, evidence analysis, deduplication and reporting."""
import asyncio
import logging
from datetime import datetime, timezone
from urllib.parse import urlsplit

from app.ai.analyzer import GeminiAnalyzer
from app.ai.fallback_analyzer import analyze_fallback
from app.ai.groq_utils import RequestMetrics, _is_rate_limit_error
from app.config import get_settings
from app.deduplication import deduplicate_articles
from app.reports.generator import generate_report
from app.reports.executive_summary import fallback_summary, generate_executive_summary
from app.schemas import ArticleAnalysis, Category, RawArticle, ReviewArticle, Update, WatchRequest, WatchResult
from app.search.service import collect
from app.search.utils import is_recent

logger = logging.getLogger(__name__)


def _provider_error_detail(error: Exception, provider_name: str) -> str:
    response = getattr(error, "response", None)
    status = getattr(error, "status_code", None)
    if not isinstance(status, int) and _is_rate_limit_error(error):
        status = 429
    body = getattr(error, "body", None)
    if body is None and response is not None:
        body = getattr(response, "text", None)
    body_text = " ".join(str(body if body is not None else error).split())[:200]
    if isinstance(status, int):
        return f"{provider_name} request failed: HTTP {status}: {body_text}"
    return f"{provider_name} request failed: {type(error).__name__}: {body_text}"


def _to_update(article: RawArticle, result: ArticleAnalysis) -> Update:
    assert result.is_material
    return Update(
        company=article.company,
        headline=article.title,
        description=article.snippet,
        published_at=article.published_at,
        source=article.source,
        url=article.url,
        category=Category(result.category.value),
        importance=result.significance,
        summary=result.update,
        importance_reason=result.significance_why,
        confidence=result.confidence,
        review_required=article.published_at is None,
    )


async def run_watch(request: WatchRequest, *, settings=None, providers=None,
                    analyzer=None, now=None) -> WatchResult:
    settings = settings or get_settings()
    provider_name = getattr(settings, "provider_display_name", "Gemini")
    collected = await collect(request, settings=settings, providers=providers, now=now)
    analyzer = analyzer or (GeminiAnalyzer(settings=settings) if settings.llm_ready else None)
    candidates = deduplicate_articles(collected.articles)
    def article_date(article):
        published = article.published_at
        if published is None:
            return datetime.min.replace(tzinfo=timezone.utc)
        return published.replace(tzinfo=timezone.utc) if published.tzinfo is None else published
    candidates.sort(key=lambda item: (article_date(item), item.search_score or 0.0), reverse=True)
    max_per_company = 1  # hard cap: article count directly controls provider spend and run time
    company_counts: dict[str, int] = {}
    articles = []
    for article in candidates:
        key = article.company.casefold()
        if company_counts.get(key, 0) >= max_per_company:
            continue
        company_counts[key] = company_counts.get(key, 0) + 1
        articles.append(article)
    updates: list[Update] = []
    review: list[ReviewArticle] = []
    errors = list(collected.errors)
    rate_limited = False
    fallback_used = analyzer is None
    local_analysis_count = 0
    manual_metrics = RequestMetrics()
    analyzer_metrics = getattr(analyzer, "request_metrics", None)
    if analyzer is None:
        errors.append(f"{provider_name} is not configured; local evidence-based analysis was used.")

    # Keep all model calls sequential. This makes the configured inter-request
    # interval meaningful and prevents already-queued calls after a 429.
    for article in articles:
        analysis_error = None
        result = None
        if analyzer is not None and not rate_limited and not getattr(analyzer, "rate_limit_reached", False):
            if analyzer_metrics is None:
                manual_metrics.record_attempt()
            try:
                result = await asyncio.to_thread(analyzer.analyze, article, request.window)
                if analyzer_metrics is None:
                    manual_metrics.record_success()
            except Exception as exc:
                analysis_error = exc
                rate_limited = _is_rate_limit_error(exc)
                if analyzer_metrics is None:
                    manual_metrics.record_error(exc)
                if not rate_limited:
                    detail = _provider_error_detail(exc, provider_name)
                    errors.append(f"Analysis failed for {article.company}: {detail}")
                logger.warning("%s analysis failed for %s (%s); using local analysis", provider_name, article.company, type(exc).__name__)

        if result is None:
            fallback_used = True
            local_analysis_count += 1
            try:
                result = analyze_fallback(article, request.window)
            except Exception as exc:
                logger.exception("Local fallback failed for %s", article.company)
                review.append(ReviewArticle(company=article.company, headline=article.title,
                    url=article.url, source=article.source, published_at=article.published_at,
                    reason=f"Both {provider_name} and local analysis failed ({type(exc).__name__}); manual review required."))
                continue
            if analysis_error is not None or analyzer is None or rate_limited:
                if rate_limited:
                    reason = f"{provider_name} rate-limited; local analysis is provisional. Verify this source."
                elif analysis_error is not None:
                    reason = f"{_provider_error_detail(analysis_error, provider_name)}; local analysis is provisional. Verify this source."
                else:
                    reason = f"{provider_name} unavailable; local analysis is provisional. Verify this source."
                review.append(ReviewArticle(company=article.company, headline=article.title,
                    url=article.url, source=article.source, published_at=article.published_at,
                    reason=reason))

        recent = is_recent(article.published_at, request.window, now)
        if recent is not True:
            if recent is None:
                review.append(ReviewArticle(company=article.company, headline=article.title,
                    url=article.url, source=article.source, published_at=None,
                    reason="outside window or undated; manual review recommended."))
            continue
        if result.is_material:
            if result.confidence < 0.6:
                review.append(ReviewArticle(company=article.company, headline=article.title,
                    url=article.url, source=article.source, published_at=article.published_at,
                    reason=f"Weak material signal (confidence {result.confidence:.2f}); manual review recommended."))
            else:
                updates.append(_to_update(article, result))
        elif article.published_at is None:
            review.append(ReviewArticle(company=article.company, headline=article.title,
                url=article.url, source=article.source, published_at=None,
                reason="outside window or undated; manual review recommended."))
        if article.extraction_error:
            review.append(ReviewArticle(company=article.company, headline=article.title,
                url=article.url, source=article.source, published_at=article.published_at,
                reason=article.extraction_error))

    # Deduplicate the resulting events too, since different headlines can describe one event.
    update_articles = [RawArticle(company=u.company, title=u.headline, url=u.url,
        snippet=u.summary, source=u.source, published_at=u.published_at) for u in updates]
    kept = deduplicate_articles(update_articles)
    kept_urls = {a.url for a in kept}
    updates = [u for u in updates if u.url in kept_urls]
    report = generate_report(request.companies, updates)
    unique_review: dict[tuple[str, str, str], ReviewArticle] = {}
    for item in review:
        parsed = urlsplit(item.url)
        key = (item.company.casefold(), parsed.netloc.casefold(), parsed.path.rstrip("/").casefold())
        if key in unique_review:
            existing = unique_review[key]
            reasons = dict.fromkeys([*existing.reason.split("; "), *item.reason.split("; ")])
            unique_review[key] = existing.model_copy(update={"reason": "; ".join(reasons)})
        else:
            unique_review[key] = item
    review = list(unique_review.values())
    report_date = (now or datetime.now(timezone.utc)).date().isoformat()
    watchlist = [
        f"{item.company}: {item.headline} ({item.reason})"
        for item in review
    ]
    summary_client = getattr(analyzer, "client", None)
    if not updates:
        summary = fallback_summary(updates, provider_display_name=provider_name, rate_limited=rate_limited)
        if rate_limited:
            summary = fallback_summary(updates, provider_display_name=provider_name, rate_limited=True)
        elif review:
            summary = [f"No update could be confirmed automatically; {len(review)} candidate article(s) remain in the review queue."]
        elif errors and not rate_limited:
            summary = ["No update could be confirmed because provider errors occurred; review the diagnostics and queued articles before concluding there was no news."]
    elif fallback_used or rate_limited or summary_client is None:
        summary = fallback_summary(updates, provider_display_name=provider_name, rate_limited=rate_limited)
    else:
        try:
            summary = await asyncio.to_thread(generate_executive_summary,
                report_date=report_date,
                window=request.window.value,
                companies=request.companies,
                updates=updates,
                watchlist=watchlist,
                settings=getattr(analyzer, "settings", settings),
                client=summary_client,
                request_metrics=analyzer_metrics or manual_metrics,
            )
        except Exception as exc:
            logger.warning("Executive summary generation failed (%s)", type(exc).__name__)
            if _is_rate_limit_error(exc):
                rate_limited = True
                fallback_used = True
            else:
                errors.append(f"Executive summary failed: {type(exc).__name__}")
                fallback_used = True
            summary = fallback_summary(updates, provider_display_name=provider_name, rate_limited=rate_limited)
    request_stats = analyzer_metrics.snapshot() if analyzer_metrics is not None else manual_metrics.snapshot()
    stats = dict(collected.stats)
    stats.update({"candidate_articles": collected.stats.get("distinct_candidates", len(candidates)),
                  "limit_excluded": collected.stats.get("limit_excluded", 0) + len(candidates) - len(articles),
                  "analysis_selected": len(articles), "analyzed": len(articles),
                  "material": len(updates), "review_required": len(review),
                  "local_analysis_count": local_analysis_count,
                  "rate_limited": int(rate_limited), "fallback_used": int(fallback_used),
                  "provider_display_name": provider_name, **request_stats})
    return WatchResult(companies=request.companies, window=request.window, updates=updates,
        summary=summary, review_articles=review, report=report, errors=errors, stats=stats)
