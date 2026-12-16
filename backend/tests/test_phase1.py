import asyncio

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import app
from app.schemas import MonitoringWindow, WatchRequest

client = TestClient(app)
FIVE = ["Stripe", "Adyen", "Block", "PayPal", "Wise"]


def test_health():
    r = client.get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_config_check_never_leaks_keys():
    body = client.get("/api/config-check").json()
    assert isinstance(body["llm_ready"], bool)
    assert "api_key" not in str(body).lower()


def test_valid_request_defaults_to_7_days():
    req = WatchRequest(companies=FIVE)
    assert req.window == MonitoringWindow.WEEK


def test_names_are_cleaned_and_deduplicated():
    req = WatchRequest(companies=["  Stripe ", "stripe", *FIVE[1:], "Marqeta"])
    assert req.companies == ["Stripe", "Adyen", "Block", "PayPal", "Wise", "Marqeta"]


def test_too_few_companies_rejected():
    with pytest.raises(ValidationError):
        WatchRequest(companies=["Stripe", "Adyen"])


def test_too_many_companies_rejected():
    with pytest.raises(ValidationError):
        WatchRequest(companies=[f"Company{i}" for i in range(11)])


def test_invalid_window_rejected():
    with pytest.raises(ValidationError):
        WatchRequest(companies=FIVE, window="90d")


def test_window_delta():
    assert MonitoringWindow.DAY.delta.total_seconds() == 24 * 3600
    assert MonitoringWindow.MONTH.delta.days == 30


def test_watch_rejects_missing_gemini_configuration(monkeypatch):
    from types import SimpleNamespace
    from app import main
    monkeypatch.setattr(main, "settings", SimpleNamespace(llm_ready=False))
    response = client.post("/api/watch", json={"companies": FIVE, "window": "7d"})
    assert response.status_code == 503
    assert "GEMINI_API_KEY" in response.json()["detail"]


def test_watch_rejects_overlapping_run(monkeypatch):
    from types import SimpleNamespace
    from app import main

    lock = asyncio.Lock()
    asyncio.run(lock.acquire())
    monkeypatch.setattr(main, "settings", SimpleNamespace(llm_ready=True))
    monkeypatch.setattr(main, "_watch_run_lock", lock)

    response = client.post("/api/watch", json={"companies": FIVE, "window": "7d"})

    lock.release()
    assert response.status_code == 409
    assert "already in progress" in response.json()["detail"]


def test_watch_returns_structured_result(monkeypatch):
    from types import SimpleNamespace
    from app import main, pipeline
    from app.schemas import WatchResult

    async def fake_run(request, settings=None):
        return WatchResult(companies=request.companies, window=request.window, updates=[],
            review_articles=[], report={name: [] for name in request.companies})

    monkeypatch.setattr(main, "settings", SimpleNamespace(llm_ready=True))
    monkeypatch.setattr(pipeline, "run_watch", fake_run)
    response = client.post("/api/watch", json={"companies": FIVE, "window": "7d"})
    assert response.status_code == 200
    assert response.json()["companies"] == FIVE
    assert response.json()["report"]["Stripe"] == []
