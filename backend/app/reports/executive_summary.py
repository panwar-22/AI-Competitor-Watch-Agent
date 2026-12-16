"""Evidence-bound Gemini executive summaries with validated local fallback."""
import json
import re
from collections import Counter
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.ai.groq_utils import RequestMetrics, _call_with_retries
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


def fallback_summary(updates: list[Update], *, provider_display_name: str | None = None,
                     rate_limited: bool = False) -> list[str]:
    if not updates:
        if rate_limited and provider_display_name:
            return [f"No material updates could be confirmed after {provider_display_name} rate limiting; candidate stories remain in the review queue."]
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


def generate_executive_summary(*, report_date: str, window: str, companies: list[str],
                               updates: list[Update], watchlist: list[str],
                               settings: Settings | None = None, client: Any | None = None,
                               request_metrics: RequestMetrics | None = None) -> list[str]:
    if not updates:
        return [EMPTY_SUMMARY]
    settings = settings or get_settings()
    if client is None:
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        client = genai.Client(api_key=settings.gemini_api_key.get_secret_value())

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
    prompt = json.dumps(payload, ensure_ascii=False)
    response = _call_with_retries(
        lambda: client.models.generate_content(
            model=settings.gemini_model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=SUMMARY_SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_json_schema=ExecutiveSummary.model_json_schema(),
                temperature=0.1,
                max_output_tokens=settings.gemini_max_tokens,
            ),
        ),
        model_name=settings.gemini_model,
        token_estimate=(len(SUMMARY_SYSTEM_PROMPT) + len(prompt)) // 4,
        metrics=request_metrics,
    )
    response_text = getattr(response, "text", None)
    if not response_text:
        raise ValueError(f"{settings.provider_display_name} returned an empty executive summary")
    try:
        result = ExecutiveSummary.model_validate_json(response_text)
    except ValidationError as exc:
        issues = "; ".join(
            f"{'.'.join(str(part) for part in issue['loc']) or 'response'}: {issue['msg']}"
            for issue in exc.errors()
        )
        raise ValueError(f"{settings.provider_display_name} executive summary validation failed: {issues}") from exc
    return result.summary
