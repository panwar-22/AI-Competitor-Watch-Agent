import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.reports.executive_summary import (
    EMPTY_SUMMARY,
    ExecutiveSummary,
    fallback_summary,
    generate_executive_summary,
)
from app.schemas import Category, Importance, Update
from app.config import Settings


class FakeModels:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.text))])


class FakeClient:
    def __init__(self, text):
        self.chat = SimpleNamespace(completions=FakeModels(text))


def sample_update(company="Stripe", category=Category.PRODUCT, importance=Importance.HIGH):
    return Update(
        company=company,
        headline="Stripe launches a new checkout feature",
        description="A new checkout feature is available.",
        published_at="2026-12-14T12:00:00Z",
        source="stripe.com",
        url="https://stripe.com/news/checkout",
        category=category,
        importance=importance,
        summary="Launches a new checkout feature for merchants.",
        importance_reason="Adds a new merchant capability.",
        confidence=0.9,
    )


def test_empty_updates_return_exact_fallback_without_calling_llm():
    assert generate_executive_summary(
        report_date="2026-12-15", window="7d", companies=[], updates=[], watchlist=[],
    ) == [EMPTY_SUMMARY]


def test_summary_uses_structured_output_and_only_provided_data():
    bullets = [
        "High-significance product launches lead the monitored companies.",
        "Partnership announcements show a shared focus on payment integrations.",
        "Two companies reported meaningful product developments this week.",
    ]
    client = FakeClient(json.dumps({"summary": bullets}))
    result = generate_executive_summary(
        report_date="2026-12-15",
        window="7d",
        companies=["Stripe", "Adyen"],
        updates=[sample_update(), sample_update("Adyen", Category.PARTNERSHIP, Importance.MEDIUM)],
        watchlist=["Wise: potential hiring update"],
        settings=Settings(groq_model="test"),
        client=client,
    )
    assert result == bullets
    request = client.chat.completions.calls[0]
    assert request["response_format"] == {"type": "json_object"}
    assert request["model"] == "test"
    prompt_data = json.loads(request["messages"][1]["content"])
    assert prompt_data["companies"] == ["Stripe", "Adyen"]
    assert len(prompt_data["updates"]) == 2
    assert prompt_data["watchlist"] == ["Wise: potential hiring update"]


@pytest.mark.parametrize("bullets", [
    ["Only one bullet."],
    ["This bullet has more than twenty words and should be rejected because it violates the strict executive summary length limit for each item."],
])
def test_summary_validation_rejects_wrong_count_or_long_bullets(bullets):
    with pytest.raises(ValidationError):
        ExecutiveSummary.model_validate({"summary": bullets})


def test_fallback_summary_is_derived_from_updates_and_within_word_limit():
    bullets = fallback_summary([sample_update(), sample_update("Adyen", Category.PARTNERSHIP, Importance.MEDIUM)])
    assert len(bullets) == 3
    assert all(len(bullet.split()) <= 20 for bullet in bullets)
