
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from app.schemas import WatchRequest, RawArticle


def is_relevant(article: RawArticle) -> bool:
    """
    Check whether the company name appears as a whole phrase
    in the article title or snippet.
    """

    title = article.title or ""
    text = f"{title} {article.snippet} {article.content or ''}"

    company = re.escape(article.company)

    pattern = rf"(?<!\w){company}(?!\w)"

    domain = (article.company_domain or "").lower().removeprefix("www.")
    host = urlparse(article.url).netloc.lower().removeprefix("www.")
    domain_mentioned = bool(domain and (domain in text.lower() or host == domain or host.endswith("." + domain)))
    name_mentioned = bool(re.search(pattern, text, re.IGNORECASE))
    if not name_mentioned and not domain_mentioned:
        return False
    in_title = bool(re.search(pattern, title, re.IGNORECASE))
    # A company mentioned only in a search snippet is weak identity evidence.
    if not in_title and not domain_mentioned:
        return False

    if article.search_score is not None and article.search_score < 0.35 and not domain_mentioned:
        return False

    lowered = text.lower()
    finance_terms = (
        "payment", "payments", "transfer", "remittance", "currency", "foreign exchange",
        "fintech", "financial", "merchant", "banking", "cash app", "square", "bitcoin",
        "wallet", "account", "card", "pricing", "product", "partnership", "revenue",
    )
    industry = (article.company_industry or "").lower()
    industry_terms = [word for word in re.findall(r"[a-z]{4,}", industry)]
    has_context = any(term in lowered for term in finance_terms + tuple(industry_terms))

    sports_terms = ("football", "basketball", "soccer", "league", "coach", "goalkeeper", "matchday", "tournament", "premier league")
    sports_only = any(term in lowered for term in sports_terms) and not has_context
    if sports_only and not domain_mentioned:
        return False

    # Common words and short brands need business context when the headline
    # doesn't identify their official domain (e.g. Block, Wise, Square).
    if article.company.casefold() in {"block", "wise", "square"} and not domain_mentioned and not has_context:
        return False
    return True


def is_within_window(
    published_at: datetime,
    request: WatchRequest,
    now: datetime | None = None
) -> bool:
    """
    Check whether an article falls within the requested
    monitoring window.
    """

    if now is None:
        now = datetime.now(timezone.utc)

    # Treat timezone-naive dates as UTC.
    if published_at.tzinfo is None:
        published_at = published_at.replace(
            tzinfo=timezone.utc
        )

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    cutoff = now - request.window.delta

    return cutoff <= published_at <= now


def filter_articles(
    articles: list[RawArticle],
    request: WatchRequest,
    now: datetime | None = None
) -> list[RawArticle]:
    """
    Remove irrelevant and outdated articles.
    Keep undated articles for separate handling.
    """

    filtered = []

    for article in articles:

        # Check whether the company is being monitored.
        if article.company.casefold() not in {
            company.casefold()
            for company in request.companies
        }:
            continue

        # Remove irrelevant articles.
        if not is_relevant(article):
            continue

        # Keep undated articles for later processing.
        if article.published_at is None:
            filtered.append(article)
            continue

        # Remove articles outside the monitoring window.
        if is_within_window(
            article.published_at,
            request,
            now
        ):
            filtered.append(article)

    return filtered
