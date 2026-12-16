"""Evidence-bound Groq executive summaries with validated local fallback."""
import json
import re
from collections import Counter
from typing import Any

from groq import Groq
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


def fallback_summary(
    updates: list[Update], *, provider_display_name: str | None = None,
    rate_limited: bool = False,
) -> list[str]:
    """Create three short statements using only structured update fields."""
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


def generate_executive_summary(
    *,
    report_date: str,
    window: str,
    companies: list[str],
    updates: list[Update],
    watchlist: list[str],
    settings: Settings | None = None,
    client: Any | None = None,
    request_metrics: RequestMetrics | None = None,
) -> list[str]:
    """Ask Groq for a structured summary; validate every bullet before returning it."""
    if not updates:
        return [EMPTY_SUMMARY]

    settings = settings or get_settings()
    if client is None:
        client = Groq(
            api_key=settings.groq_api_key.get_secret_value(),
            max_retries=0,
        )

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
    schema = json.dumps(ExecutiveSummary.model_json_schema(), ensure_ascii=False)
    messages = [
                {
                    "role": "system",
                    "content": f"{SUMMARY_SYSTEM_PROMPT}\n\nResponse JSON Schema:\n{schema}",
                },
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ]
    response = _call_with_retries(
        lambda: client.chat.completions.create(
            model=settings.groq_model,
            messages=messages,
            response_format={"type": "json_object"},
            temperature=0.1,
            max_tokens=settings.groq_max_tokens,
        ),
        model_name=settings.groq_model,
        token_estimate=sum(len(str(message.get("content", ""))) for message in messages) // 4,
        metrics=request_metrics,
    )
    choices = getattr(response, "choices", None)
    text = choices[0].message.content if choices else None
    if not text:
        raise ValueError(f"{settings.provider_display_name} returned an empty executive summary")
    try:
        result = ExecutiveSummary.model_validate_json(text)
    except ValidationError as exc:
        issues = "; ".join(
            f"{'.'.join(str(part) for part in issue['loc']) or 'response'}: {issue['msg']}"
            for issue in exc.errors()
        )
        raise ValueError(f"{settings.provider_display_name} executive summary validation failed: {issues}") from exc
    return result.summary
