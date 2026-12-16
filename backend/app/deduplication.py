"""Dependency-free article deduplication with a credible-source preference."""
import re
from difflib import SequenceMatcher
from urllib.parse import urlsplit, urlunsplit

from app.schemas import RawArticle

PRIMARY_HINTS = (".gov", ".edu", "sec.gov", "ir.", "investor", "newsroom", "press")
CREDIBLE_HINTS = ("reuters", "bloomberg", "ft.com", "wsj", "apnews", "bbc", "cnbc")


def _canonical_url(url: str) -> str:
    try:
        p = urlsplit(url.strip())
        host = p.netloc.lower().removeprefix("www.")
        path = p.path.rstrip("/")
        scheme = "https" if p.scheme.lower() in {"http", "https"} else p.scheme.lower()
        return urlunsplit((scheme, host, path, "", ""))
    except ValueError:
        return url.strip().lower()


def _tokens(article: RawArticle) -> set[str]:
    text = f"{article.title} {article.snippet} {article.content or ''}".lower()
    return {w for w in re.findall(r"[a-z0-9]+", text) if len(w) > 2}


def _source_rank(article: RawArticle) -> tuple[int, int, float, int]:
    host = (article.source or urlsplit(article.url).netloc).lower()
    return (
        int(any(hint in host for hint in PRIMARY_HINTS)),
        int(any(hint in host for hint in CREDIBLE_HINTS)),
        article.search_score or 0.0,
        len(article.content or ""),
    )


def deduplicate_articles(articles: list[RawArticle], threshold: float = 0.78) -> list[RawArticle]:
    """Collapse exact URLs and high-overlap copies, retaining the strongest evidence."""
    ranked: list[RawArticle] = []
    for article in sorted(articles, key=_source_rank, reverse=True):
        toks = _tokens(article)
        title = " ".join(re.findall(r"[a-z0-9]+", article.title.casefold()))
        duplicate = False
        for kept in ranked:
            if article.company.casefold() != kept.company.casefold():
                continue
            if _canonical_url(article.url) == _canonical_url(kept.url):
                duplicate = True
                break
            other_title = " ".join(re.findall(r"[a-z0-9]+", kept.title.casefold()))
            if title and other_title and SequenceMatcher(None, title, other_title).ratio() >= 0.92:
                duplicate = True
                break
            other = _tokens(kept)
            similarity = len(toks & other) / max(1, len(toks | other))
            if similarity >= threshold:
                duplicate = True
                break
        if not duplicate:
            ranked.append(article)
    return ranked
