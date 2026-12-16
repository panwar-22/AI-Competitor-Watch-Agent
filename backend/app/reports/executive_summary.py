"""Evidence-bound Gemini executive summaries with validated local fallback."""
import json
import re
from collections import Counter

from google import genai
from google.genai import types
from pydantic import BaseModel, Field, field_validator

from app.config import Settings, get_settings
from app.schemas import Update

EMPTY_SUMMARY = "No material updates met the confidence threshold in this window."

SUMMARY_SYSTEM_PROMPT = """You are a Competitive Intelligence Analyst. Given structured updates and a watchlist, write 3–5 Executive Summary bullets, each no more than 20 words, highlighting the most important cross-company signals. Reference only the provided updates; never add outside facts. Lead with High-significance items and group common themes. Do not write markdown, numbering, or a company-by-company recap. Return JSON only in the form {\"summary\": [\"bullet\", ...]}."""


class ExecutiveSummary(BaseModel):
    summary: list[str] = Field(min_length=3, max_length=5)

    @field_validator("summary")
    @classmethod
    def validate_bullets(cls, bullets: list[str]) -> list[str]:
        for bullet in bullets:
            if not bullet.strip():
                raise ValueError("Summary bullets cannot be empty")
            if len(bullet.split()) > 20:
                raise ValueError("Executive summary bullets must contain 20 words or fewer")
            if re.match(r"^\s*(?:[-*#]|\d+[.)])\s*", bullet):
                raise ValueError("Summary bullets must not include markdown or numbering")
        return bullets


def fallback_summary(updates: list[Update]) -> list[str]:
    """Create three short statements using only structured update fields."""
    if not updates:
        return [EMPTY_SUMMARY]

    high_count = sum(update.importance.value == "High" for update in updates)
    company_count = len({update.company for update in updates})
    category_counts = Counter(update.category.value for update in updates)
    top_categories = [name for name, count in category_counts.most_common() if count == max(category_counts.values())]
    category_text = ", ".join(top_categories[:3])
    company_label = "company" if company_count == 1 else "companies"
    high_label = "update" if high_count == 1 else "updates"

    return [
        f"{high_count} high-significance {high_label} led this window.",
        f"Updates covered {len(category_counts)} categories, led by {category_text}.",
        f"{company_count} {company_label} had validated material updates.",
    ]


def generate_executive_summary(
    *,
    report_date: str,
    window: str,
    companies: list[str],
    updates: list[Update],
    watchlist: list[str],
    settings: Settings | None = None,
    client=None,
) -> list[str]:
    """Ask Gemini for a structured summary; validate every bullet before returning it."""
    if not updates:
        return [EMPTY_SUMMARY]

    settings = settings or get_settings()
    if client is None:
        key = settings.gemini_api_key
        if not key or not key.get_secret_value():
            raise RuntimeError("Gemini is not configured for executive summaries")
        client = genai.Client(api_key=key.get_secret_value())

    payload = {
        "report_date": report_date,
        "window": window,
        "companies": companies,
        "updates": [{
            "company": update.company,
            "category": update.category.value,
            "update": update.summary,
            "significance": update.importance.value,
            "significance_why": update.importance_reason,
        } for update in updates],
        "watchlist": watchlist,
    }
    response = client.models.generate_content(
        model=settings.gemini_model,
        contents=[SUMMARY_SYSTEM_PROMPT, json.dumps(payload, ensure_ascii=False)],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=ExecutiveSummary,
            temperature=0.1,
        ),
    )
    text = getattr(response, "text", None)
    if not text:
        raise ValueError("Gemini returned an empty executive summary")
    result = ExecutiveSummary.model_validate_json(text)
    if len(result.summary) < 3:
        raise ValueError("Executive summary must contain 3 to 5 bullets when updates exist")
    return result.summary
