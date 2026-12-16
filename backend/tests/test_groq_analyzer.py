import json
from datetime import datetime, timezone
from types import SimpleNamespace

import groq
import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.ai.analyzer import GroqAnalyzer
from app.config import Settings
from app.schemas import RawArticle

RECENT = datetime.now(timezone.utc)


class FakeCompletions:
    def __init__(self, text, errors=None):
        self.text = text
        self.calls = []
        self.errors = list(errors or [])

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.errors:
            raise self.errors.pop(0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.text))]
        )


class FakeClient:
    def __init__(self, text, errors=None):
        self.chat = SimpleNamespace(
            completions=FakeCompletions(text, errors=errors)
        )


def settings() -> Settings:
    return Settings(
        _env_file=None,
        groq_api_key=SecretStr("test-key"),
        groq_model="test-model",
    )


def article() -> RawArticle:
    return RawArticle(
        company="Example AI",
        title="Example AI launches a platform",
        url="https://example.com/news",
        source="example.com",
        content="Evidence text",
        published_at=RECENT,
    )


def material_payload() -> dict:
    return {
        "is_material": True,
        "reason": "New product launch",
        "category": "Product",
        "significance": "High",
        "significance_why": "Adds an important capability",
        "update": "Launches a workflow platform for enterprise customers.",
        "source_date": RECENT.date().isoformat(),
        "confidence": 0.93,
    }


def groq_error(error_type, status_code: int, headers=None):
    response = httpx.Response(
        status_code,
        headers=headers,
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
    )
    return error_type(
        "provider error",
        response=response,
        body={"error": {"message": "provider error"}},
    )


def test_material_article_uses_groq_json_mode_and_pydantic_schema():
    client = FakeClient(json.dumps(material_payload()))
    analyzer = GroqAnalyzer(settings=settings(), client=client)

    result = analyzer.analyze(article(), "7d")

    request = client.chat.completions.calls[0]
    assert result.is_material and result.category.value == "Product"
    assert request["model"] == "test-model"
    assert request["max_tokens"] == 512
    assert request["response_format"] == {"type": "json_object"}
    assert "Response JSON Schema" in request["messages"][0]["content"]


@pytest.mark.parametrize("text", ["", "not json", '{"is_material": true}'])
def test_invalid_or_incomplete_model_responses_surface_as_errors(text):
    analyzer = GroqAnalyzer(settings=settings(), client=FakeClient(text))

    with pytest.raises((ValueError, json.JSONDecodeError)) as caught:
        analyzer.analyze(article())

    if isinstance(caught.value.__cause__, ValidationError):
        assert "response validation failed" in str(caught.value)
        assert "reason:" in str(caught.value)


def test_undated_article_skips_groq_call():
    client = FakeClient("should not be called")
    analyzer = GroqAnalyzer(settings=settings(), client=client)
    undated = RawArticle(
        company="Example AI",
        title="Example AI update",
        url="https://example.com",
    )

    result = analyzer.analyze(undated)

    assert not result.is_material
    assert result.reason == "outside window or undated"
    assert result.confidence == 1.0
    assert client.chat.completions.calls == []


def test_retries_server_errors_with_retry_after(monkeypatch):
    error = groq_error(groq.APIStatusError, 503, {"Retry-After": "0.25"})
    client = FakeClient(json.dumps(material_payload()), errors=[error])
    delays = []
    monkeypatch.setattr("app.ai.groq_utils.time.sleep", delays.append)
    monkeypatch.setattr("app.ai.groq_utils.random.uniform", lambda _start, _end: 0.0)
    analyzer = GroqAnalyzer(settings=settings(), client=client)

    result = analyzer.analyze(article())

    assert result.is_material
    assert len(client.chat.completions.calls) == 2
    assert delays == [1.0]


def test_rate_limit_retries_then_short_circuits_further_analysis(monkeypatch):
    error = groq_error(groq.RateLimitError, 429, {"Retry-After": "0"})
    client = FakeClient("{}", errors=[error, error])
    monkeypatch.setattr("app.ai.groq_utils.time.sleep", lambda _delay: None)
    analyzer = GroqAnalyzer(settings=settings(), client=client)

    with pytest.raises(groq.RateLimitError):
        analyzer.analyze(article())
    with pytest.raises(RuntimeError, match="rate limit"):
        analyzer.analyze(article())

    assert analyzer.rate_limit_reached
    assert len(client.chat.completions.calls) == 2
    assert analyzer.request_metrics.snapshot() == {
        "requests_attempted": 2,
        "requests_succeeded": 0,
        "requests_rate_limited": 2,
        "requests_failed": 0,
        "last_error_status": 429,
        "last_error_code": 429,
    }


def test_unauthorized_error_is_not_retried():
    error = groq_error(groq.AuthenticationError, 401)
    client = FakeClient("{}", errors=[error])
    analyzer = GroqAnalyzer(settings=settings(), client=client)

    with pytest.raises(groq.AuthenticationError):
        analyzer.analyze(article())

    assert len(client.chat.completions.calls) == 1


def test_secret_is_masked_in_settings_repr():
    configured = settings()
    assert "test-key" not in repr(configured)
    assert "**********" in repr(configured)
