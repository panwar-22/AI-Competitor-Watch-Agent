import json
from types import SimpleNamespace
from datetime import datetime, timezone

import pytest
from google.genai.errors import ClientError, ServerError
from pydantic import SecretStr, ValidationError

from app.ai.analyzer import GeminiAnalyzer, GeminiRateLimitError
from app.config import Settings
from app.schemas import RawArticle
from app.ai.parser import parse_analysis_response
from app.ai.prompts import build_analysis_prompt

RECENT = datetime.now(timezone.utc)


class FakeModels:
    def __init__(self, text, errors=None):
        self.text = text
        self.calls = []
        self.errors = list(errors or [])

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self.errors:
            raise self.errors.pop(0)
        return SimpleNamespace(text=self.text)


class FakeClient:
    def __init__(self, text, errors=None):
        self.models = FakeModels(text, errors=errors)


def test_material_article_uses_structured_json_schema():
    payload = {"is_material": True, "reason": "New platform launch", "category": "Product",
        "significance": "High", "significance_why": "Expands enterprise offering",
        "update": "Launches a workflow platform for enterprise customers.", "source_date": RECENT.date().isoformat(), "confidence": 0.93}
    client = FakeClient(json.dumps(payload))
    settings = Settings(gemini_api_key=SecretStr("test"), gemini_min_request_interval_seconds=0)
    analyzer = GeminiAnalyzer(settings=settings, client=client)
    article = RawArticle(company="Example AI", title="Example AI launches platform",
        url="https://example.com/news", source="example.com", content="Evidence text", published_at=RECENT)
    result = analyzer.analyze(article, "7d")
    assert result.is_material and result.category.value == "Product"
    assert result.source_date == RECENT.date().isoformat()
    assert client.models.calls[0]["config"].response_mime_type == "application/json"


@pytest.mark.parametrize("text", ["", "not json", '{"is_material": true}'])
def test_bad_responses_raise_validation_error(text):
    analyzer = GeminiAnalyzer(
        settings=Settings(gemini_api_key=SecretStr("test"), gemini_min_request_interval_seconds=0),
        client=FakeClient(text),
    )
    article = RawArticle(company="Example AI", title="Example AI update", url="https://example.com", published_at=RECENT)
    with pytest.raises((ValueError, ValidationError)):
        analyzer.analyze(article)


def test_non_material_confidence_is_preserved():
    result = parse_analysis_response(json.dumps({
        "is_material": False, "reason": "No concrete business development",
        "category": None, "significance": None, "significance_why": None,
        "update": None, "source_date": None, "confidence": 0.1,
    }))
    assert result.is_material is False and result.confidence == 0.1


def test_prompt_uses_input_shape_without_inventing_metadata():
    article = RawArticle(company="Example AI", title="Example AI announces a feature",
        url="https://example.com/news", source="example.com", snippet="Evidence", content="Page text",
        published_at=RECENT)
    prompt = json.loads(build_analysis_prompt(article, "7d"))
    assert prompt["company"] == {"name": "Example AI", "domain": None, "hq": None, "industry": None}
    assert prompt["source_name"] == "example.com"
    assert prompt["source_url"] == "https://example.com/news"
    assert prompt["publish_date"] == RECENT.date().isoformat()
    assert prompt["window_days"] == 7
    assert "Page text" in prompt["text"]


def test_undated_article_is_deterministically_non_material():
    client = FakeClient("should not be called")
    analyzer = GeminiAnalyzer(settings=Settings(gemini_api_key=SecretStr("test"), gemini_min_request_interval_seconds=0), client=client)
    article = RawArticle(company="Example AI", title="Example AI launches a feature", url="https://example.com")
    result = analyzer.analyze(article, "7d")
    assert result.is_material is False
    assert result.reason == "outside window or undated"
    assert result.confidence == 1.0
    assert client.models.calls == []


@pytest.mark.parametrize(
    ("status_code", "error_type"),
    [(503, ServerError)],
)
def test_retries_transient_gemini_errors_and_honors_retry_after(
    monkeypatch, status_code, error_type
):
    payload = {"is_material": True, "reason": "New product launch", "category": "Product",
        "significance": "High", "significance_why": "Adds a new capability",
        "update": "Launches a new customer analytics product.", "confidence": 0.9}
    delay = 0.25
    error = error_type(
        status_code,
        {"message": "Temporary service limit"},
        response=SimpleNamespace(headers={"Retry-After": str(delay)}),
    )
    client = FakeClient(json.dumps(payload))
    client.models.errors = [error]
    delays = []
    monkeypatch.setattr("app.ai.analyzer.time.sleep", delays.append)
    analyzer = GeminiAnalyzer(
        settings=Settings(gemini_api_key=SecretStr("test"), gemini_min_request_interval_seconds=0),
        client=client,
    )
    article = RawArticle(company="Example AI", title="Example AI launches analytics",
        url="https://example.com/news", published_at=RECENT)

    result = analyzer.analyze(article)

    assert result.is_material
    assert len(client.models.calls) == 2
    assert delays == [delay]


def test_gemini_rate_limit_fails_fast_and_skips_remaining_articles():
    client = FakeClient("{}", errors=[ClientError(429, {"message": "Quota exceeded"})])
    analyzer = GeminiAnalyzer(
        settings=Settings(gemini_api_key=SecretStr("test"), gemini_min_request_interval_seconds=0),
        client=client,
    )
    article = RawArticle(
        company="Example AI",
        title="Example AI announces a product",
        url="https://example.com/news",
        published_at=RECENT,
    )

    with pytest.raises(ClientError):
        analyzer.analyze(article)
    with pytest.raises(GeminiRateLimitError):
        analyzer.analyze(article)

    assert len(client.models.calls) == 1


def test_does_not_retry_permanent_gemini_errors():
    error = ClientError(400, {"message": "Invalid request"})
    client = FakeClient("{}", errors=[error])
    analyzer = GeminiAnalyzer(
        settings=Settings(gemini_api_key=SecretStr("test"), gemini_min_request_interval_seconds=0),
        client=client,
    )
    article = RawArticle(company="Example AI", title="Example AI update",
        url="https://example.com/news", published_at=RECENT)

    with pytest.raises(ClientError):
        analyzer.analyze(article)

    assert len(client.models.calls) == 1


def test_gemini_requests_respect_configured_minimum_interval(monkeypatch):
    from app.ai import analyzer as analyzer_module

    now = [0.0]
    delays = []

    def fake_sleep(delay):
        delays.append(delay)
        now[0] += delay

    monkeypatch.setattr(analyzer_module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(analyzer_module.time, "sleep", fake_sleep)
    monkeypatch.setattr(analyzer_module, "_next_request_at", 0.0)

    analyzer_module._wait_for_request_slot(4.0)
    analyzer_module._wait_for_request_slot(4.0)

    assert delays == [4.0]
