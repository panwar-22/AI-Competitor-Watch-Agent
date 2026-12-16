"""Article extraction and URL resolution."""

from app.extraction.url_resolver import resolve_url
from app.extraction.article_extractor import extract_article

__all__ = ["resolve_url", "extract_article"]