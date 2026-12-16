"""Decides WHICH questions we ask the search engine for each company.

Every Tavily query costs 1 credit, so we keep the default list short:
  news (recent press) + announcements (blogs/company sites) + hiring (job pages)
Focus areas chosen by the user add one extra query each."""
from app.schemas import Category

FOCUS_QUERIES = {
    Category.PRODUCT: "{c} new product launch feature release",
    Category.PRICING: "{c} pricing change new plans fees",
    Category.PARTNERSHIP: "{c} partnership announces collaboration",
    Category.FUNDING: "{c} funding round raises investment",
    Category.ACQUISITION: "{c} acquires acquisition merger",
    Category.TECHNOLOGY: "{c} technology platform engineering announcement",
}


def build_queries(company: str, focus_areas: list[Category], *, domain: str = "", industry: str = "", hq: str = "") -> list[tuple[str, str]]:
    """Build one focused news query per company to reduce noise and API calls."""
    identity = " ".join(part for part in (f'"{company}"', domain, industry, hq) if part)
    focus_text = " ".join(
        template.format(c="") for area in focus_areas
        if (template := FOCUS_QUERIES.get(area))
    )
    topics = focus_text or "product pricing partnership funding leadership regulation"
    return [("news", f"{identity} latest business news {topics}".strip())]
