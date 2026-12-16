"""Small evidence-only classifier used when Gemini is unavailable or quota-limited."""
import re

from app.schemas import ArticleAnalysis, AnalysisCategory, Importance
from app.search.utils import is_recent


_CUES: tuple[tuple[AnalysisCategory, tuple[str, ...]], ...] = (
    (AnalysisCategory.PRICING, ("pricing", "price increase", "price cut", "fees", "subscription plan")),
    (AnalysisCategory.FUNDING_MA, ("funding", "raises", "raised", "investment round", "acquires", "acquisition", "merger", "merges")),
    (AnalysisCategory.PARTNERSHIP, ("partnership", "partners with", "collaboration", "teams up with")),
    (AnalysisCategory.PRODUCT, ("launches", "launched", "launch", "unveils", "introduces", "rolls out", "releases", "new product", "new feature")),
    (AnalysisCategory.LEADERSHIP, ("appoints", "appointed", "names .* ceo", "steps down", "resigns")),
    (AnalysisCategory.LEGAL_REGULATORY, ("regulator", "regulatory approval", "investigation", "settlement", "lawsuit", "fined", "license")),
    (AnalysisCategory.HIRING, ("layoffs", "job cuts", "workforce reduction", "hiring", "hires")),
    (AnalysisCategory.CUSTOMER, ("customer win", "selected by", "chosen by", "contract with", "customer agreement")),
    (AnalysisCategory.OTHER, ("open sources", "open-source", "patent", "technology platform")),
)
_ACTION_RE = re.compile(r"\b(?:announce[sd]?|launch(?:es|ed)?|introduc(?:es|ed)|acquir(?:es|ed)|rais(?:es|ed)|secur(?:es|ed)|appoint(?:s|ed)|name[ds]?|partner(?:s|ed)|sign(?:s|ed)|releas(?:es|ed)|cut(?:s)?|settle(?:s|d)|fine[ds]?|receiv(?:es|ed)|approv(?:es|ed))\b", re.I)
_HIGH_RE = re.compile(r"\b(?:acquisition|acquires|merger|funding round|raises? \$|regulatory approval|settlement|layoffs|job cuts|fine[ds]?)\b", re.I)
_MEDIUM_RE = re.compile(r"\b(?:launch|introduc|partnership|pricing|appoint|customer agreement|selected by)\w*\b", re.I)


def analyze_fallback(article, monitoring_window="7d") -> ArticleAnalysis:
    """Produce a conservative, extractive analysis without making a model call."""
    if is_recent(article.published_at, monitoring_window) is not True:
        return ArticleAnalysis(is_material=False, reason="outside window or undated", confidence=1.0)

    text = f"{article.title or ''} {article.snippet or ''} {article.content or ''}"[:12000]
    evidence = " ".join((article.title or "", article.snippet or ""))
    category = None
    matched_cue = None
    for candidate, cues in _CUES:
        cue = next((cue for cue in cues if re.search(r"\b" + cue + r"\b", text, re.I)), None)
        if cue:
            category, matched_cue = candidate, cue
            break

    if category is None or not _ACTION_RE.search(evidence):
        return ArticleAnalysis(is_material=False, reason="No clear dated business event in title or snippet", confidence=0.58)

    if _HIGH_RE.search(evidence):
        importance = Importance.HIGH
    elif _MEDIUM_RE.search(evidence):
        importance = Importance.MEDIUM
    else:
        importance = Importance.LOW

    title_words = (article.title or "").split()
    update = " ".join(title_words[:22]).rstrip(" .,:;")
    if not update:
        return ArticleAnalysis(is_material=False, reason="No usable headline evidence", confidence=0.5)
    return ArticleAnalysis(
        is_material=True,
        reason=f"Headline contains a concrete {matched_cue} business-event cue; classified locally.",
        category=category,
        significance=importance,
        significance_why="Provisional significance based on the headline; verify in the cited source.",
        update=update,
        source_date=article.published_at.date().isoformat(),
        confidence=0.66,
    )
