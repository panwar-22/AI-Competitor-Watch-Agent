
import asyncio
import logging

from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from app.config import Settings, get_settings
from app.deduplication import deduplicate_articles
from app.schemas import RawArticle, WatchRequest
from app.filtering import is_relevant

from app.search.google_news_rss import GoogleNewsRSS
from app.search.queries import build_queries
from app.search.brave import BraveSearch
from app.search.tavily_client import TavilyClient
from app.search.utils import is_recent, parse_date

from app.extraction.url_resolver import resolve_url
from app.extraction.article_extractor import extract_article


logger = logging.getLogger(__name__)


class CollectionResult(BaseModel):
    """Result returned after collecting and filtering search results."""

    articles: list[RawArticle]
    errors: list[str]
    stats: dict[str, int]


@dataclass
class _Job:
    """Represents one search task."""

    company: str
    provider: object
    query: str
    topic: str
    domain: str = ""
    industry: str = ""


def _build_providers(settings: Settings):
    """Initialize available search providers."""

    providers = []
    errors = []
    proxy = getattr(settings, "outbound_proxy_url", None)

    if settings.search_provider == "google_news_rss":
        providers.append(GoogleNewsRSS(settings.http_timeout, settings.search_max_results, proxy=proxy))
        return providers, errors
    if settings.search_ready and settings.search_provider == "tavily":
        providers.append(TavilyClient(
            settings.tavily_api_key,
            settings.search_max_results,
            min(settings.http_timeout, 15.0),
            proxy=proxy,
        ))
    elif settings.search_ready and settings.search_provider == "brave":
        providers.append(BraveSearch(
            settings.brave_api_key,
            settings.search_max_results,
            settings.http_timeout,
            proxy=proxy,
        ))
    else:
        key_name = "TAVILY_API_KEY" if settings.search_provider == "tavily" else "BRAVE_API_KEY"
        errors.append(f"{settings.search_provider.title()} is not configured (set {key_name}) - using Google News RSS only.")

    # RSS remains a no-key fallback when using a paid search provider.
    providers.append(GoogleNewsRSS(settings.http_timeout, settings.search_max_results, proxy=proxy))

    return providers, errors


async def collect(
    request: WatchRequest,
    settings: Settings | None = None,
    providers: list | None = None,
    now: datetime | None = None
) -> CollectionResult:
    """
    Run searches, filter results, resolve URLs and extract article content.
    """

    settings = settings or get_settings()
    now = now or datetime.now(timezone.utc)

    errors: list[str] = []

    if providers is None:
        providers, errors = _build_providers(settings)

    # STEP 1: Create search jobs.
    jobs: list[_Job] = []

    for company in request.companies:
        profile = next((value for name, value in request.company_profiles.items()
                        if name.casefold() == company.casefold()), {})
        domain = (profile.get("domain") or "").strip().lower()
        domain = domain.removeprefix("https://").removeprefix("http://").strip("/")
        industry = (profile.get("industry") or "").strip()
        hq = (profile.get("hq") or "").strip()

        for provider in providers:

            if provider.name == "tavily":

                jobs.extend(
                    [
                        _Job(company, provider, query, topic, domain, industry)
                        for topic, query in build_queries(
                            company, request.focus_areas, domain=domain, industry=industry, hq=hq
                        )
                    ]
                )

            elif provider.name == "brave":
                jobs.append(_Job(company, provider, f'"{company}" {domain} {industry}'.strip(), "news", domain, industry))

            else:

                jobs.append(
                    _Job(company, provider, f'"{company}" {domain} {industry}'.strip(), "news", domain, industry)
                )

    # STEP 2: Execute searches concurrently.
    sem = asyncio.Semaphore(settings.max_concurrency)

    async def run(job: _Job) -> tuple[list[RawArticle], bool]:

        async with sem:

            try:
                results = await job.provider.search(
                    job.company,
                    job.query,
                    request.window,
                    job.topic
                )
                articles = [article.model_copy(update={
                    "company_domain": job.domain or None,
                    "company_industry": job.industry or None,
                }) for article in results]
                return articles, False

            except Exception as exc:

                msg = (
                    f"{job.provider.name} / "
                    f"{job.company}: {type(exc).__name__}: {exc}"
                )

                logger.warning(msg)
                errors.append(msg)

                return [], True

    batches = await asyncio.gather(
        *(run(job) for job in jobs)
    )

    fetched = [
        article
        for batch, _failed in batches
        for article in batch
    ]
    zero_hit = sum(1 for batch, failed in batches if not batch and not failed)

    # STEP 3: Initialize statistics.
    stats = {
        "searches": len(jobs),
        "zero_hit": zero_hit,
        "fetched": len(fetched),
        "not_mentioning_company": 0,
        "too_old": 0,
        "undated_kept": 0,
        "kept": 0,
        "urls_resolved": 0,
        "extraction_succeeded": 0,
        "extraction_failed": 0
    }

    # STEP 4: Apply relevance and date filtering.
    kept: list[RawArticle] = []

    for article in fetched:

        if not is_relevant(article):
            stats["not_mentioning_company"] += 1
            continue

        recent = is_recent(
            article.published_at,
            request.window,
            now
        )

        if recent is False:
            stats["too_old"] += 1
            continue

        if recent is None:
            stats["undated_kept"] += 1

        kept.append(article)

    distinct_articles = deduplicate_articles(kept)
    stats["distinct_candidates"] = len(distinct_articles)
    distinct_articles.sort(
        key=lambda article: parse_date(article.published_at).timestamp()
        if parse_date(article.published_at) else float("-inf"),
        reverse=True,
    )
    per_company: dict[str, int] = {}
    selected: list[RawArticle] = []
    max_per_company = 1
    for article in distinct_articles:
        company_key = article.company.casefold()
        if per_company.get(company_key, 0) >= max_per_company:
            continue
        per_company[company_key] = per_company.get(company_key, 0) + 1
        selected.append(article)

    stats["limit_excluded"] = len(distinct_articles) - len(selected)
    stats["kept"] = len(selected)
    stats["analysis_selected"] = len(selected)

    # STEP 5: Resolve URLs and extract article content.
    extraction_sem = asyncio.Semaphore(settings.max_concurrency)

    async with httpx.AsyncClient(
        timeout=settings.http_timeout,
        follow_redirects=True,
        proxy=getattr(settings, "outbound_proxy_url", None),
    ) as client:

        async def enrich(article: RawArticle) -> RawArticle:
            """Resolve an article URL and extract its content."""

            async with extraction_sem:

                try:
                    original_url = article.url

                    resolved_url = await resolve_url(
                        original_url,
                        client
                    )

                    if resolved_url and resolved_url != original_url:
                        stats["urls_resolved"] += 1

                    content = article.content

                    # Extract only when content is not already available.
                    if not content:
                        content = await extract_article(
                            resolved_url or original_url,
                            client
                        )

                    if content:
                        stats["extraction_succeeded"] += 1
                    else:
                        stats["extraction_failed"] += 1

                    return article.model_copy(
                        update={
                            "url": resolved_url or original_url,
                            "content": content,
                            "extraction_error": None if content else "Article text could not be extracted; analysis uses search evidence.",
                        }
                    )

                except Exception as exc:
                    logger.warning(
                        "Enrichment failed for %s: %s",
                        urlparse(article.url).netloc or "unknown host",
                        type(exc).__name__
                    )

                    stats["extraction_failed"] += 1
                    return article.model_copy(update={
                        "extraction_error": "URL resolution or article extraction failed; analysis uses search evidence."
                    })

        async def enrich_with_deadline(article: RawArticle) -> RawArticle:
            # Publisher redirects and article pages are third-party dependencies.
            # Bound their combined latency so a slow site cannot stall the whole watch.
            try:
                return await asyncio.wait_for(enrich(article), timeout=8.0)
            except asyncio.TimeoutError:
                stats["extraction_failed"] += 1
                logger.warning("Article enrichment timed out for %s", urlparse(article.url).netloc or "unknown host")
                return article.model_copy(update={
                    "extraction_error": "Article extraction timed out; analysis uses search evidence."
                })

        enriched_articles = await asyncio.gather(
            *(enrich_with_deadline(article) for article in selected)
        )

    # STEP 6: Return enriched articles and statistics.
    logger.info(
        "Collection and extraction finished: %s",
        stats
    )

    return CollectionResult(
        articles=enriched_articles,
        errors=errors,
        stats=stats
    )
