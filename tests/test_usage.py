"""Tests for LLM usage accounting and the cost report."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest
from starlette.testclient import TestClient

from mcptube import usage
from mcptube.config import settings
from mcptube.llm import LLMClient


def _response(prompt=1000, cached=400, output=100, content='["AI"]', **extra):
    tokens = NS(
        prompt_tokens=prompt, completion_tokens=output,
        prompt_tokens_details=NS(cached_tokens=cached), **extra,
    )
    return NS(usage=tokens, choices=[NS(message=NS(content=content))])


@pytest.fixture(autouse=True)
def prices(monkeypatch):
    def set_prices(price_in=None, cached=None, output=None):
        monkeypatch.setattr(settings, "llm_price_input", price_in)
        monkeypatch.setattr(settings, "llm_price_cached_input", cached)
        monkeypatch.setattr(settings, "llm_price_output", output)

    set_prices()
    return set_prices


@pytest.fixture
def call(monkeypatch):
    def run(response, listed=0.0):
        with (
            patch("mcptube.usage.litellm.completion", return_value=response),
            patch("mcptube.usage.litellm.completion_cost", return_value=listed),
        ):
            return usage.completion(model="any/model", messages=[{"role": "user", "content": "hi"}])

    return run


def _totals(days=1):
    return usage.get_usage_store().report(days)["totals"]


def test_tokens_are_recorded_and_unknown_cost_is_not_zero(call):
    call(_response())
    assert _totals() == {
        "calls": 1, "input_tokens": 1000, "cached_tokens": 400, "output_tokens": 100,
        "cost": None, "unpriced_calls": 1,
    }


def test_configured_prices_apply_to_any_model_and_to_past_calls(call, prices):
    call(_response())
    prices(2.0, 0.5, 10.0)
    call(_response())
    # 600 new + 400 cached + 100 output tokens, twice
    assert _totals()["cost"] == pytest.approx(2 * (600 * 2 + 400 * 0.5 + 100 * 10) / 1e6)
    assert _totals()["unpriced_calls"] == 0
    prices(2.0, None, 10.0)
    assert _totals()["cost"] == pytest.approx(2 * (1000 * 2 + 100 * 10) / 1e6)
    prices(2.0, 0.5, None)
    assert _totals()["cost"] is None


def test_cost_sources_by_priority(call, prices):
    call(_response(), listed=0.25)
    assert _totals()["cost"] == pytest.approx(0.25)
    prices(1.0, 1.0, 1.0)
    call(_response(cost=0.5), listed=0.25)
    assert _totals()["cost"] == pytest.approx(0.75)
    call(_response(), listed=0.25)
    assert _totals()["cost"] == pytest.approx(0.75 + 1100 / 1e6)


def test_missing_token_counts_are_estimated(call):
    call(NS(usage=None, choices=[NS(message=NS(content="A short answer."))]))
    totals = _totals()
    assert totals["input_tokens"] > 0
    assert totals["output_tokens"] > 0


def test_accounting_failure_does_not_lose_the_answer(call):
    response = _response()
    with patch.object(usage.get_usage_store(), "add", side_effect=OSError("disk full")):
        assert call(response) is response


def test_calls_are_attributed_to_their_use(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    client = LLMClient()
    with patch("mcptube.usage.litellm.completion", return_value=_response()):
        client.classify("T", "D", "C")
        client._complete("p")
    names = {row["name"] for row in usage.get_usage_store().report(1)["operations"]}
    assert names == {"classification", "other"}


def _add(store, when, tokens=10):
    store.add(
        operation="ask", model="m", input_tokens=tokens, cached_tokens=0,
        output_tokens=0, created_at=when,
    )


def test_periods_cover_every_day_in_the_users_time_zone(tmp_path):
    store = usage.UsageStore(tmp_path / "usage.db")
    now = datetime.now(UTC)
    _add(store, now, 1)
    _add(store, now - timedelta(days=6, hours=now.hour, minutes=now.minute), 2)
    _add(store, now - timedelta(days=8), 4)
    report = store.report(7)
    assert (report["unit"], len(report["periods"])) == ("day", 7)
    assert report["totals"]["input_tokens"] == 3
    assert report["periods"][-1]["name"] == f"{now:%Y-%m-%d}"
    assert [p["input_tokens"] for p in report["periods"]] == [2, 0, 0, 0, 0, 0, 1]

    for offset in (-600, 840):
        shifted = store.report(7, offset)
        assert shifted["periods"][-1]["name"] == f"{now + timedelta(minutes=offset):%Y-%m-%d}"
        assert sum(p["calls"] for p in shifted["periods"]) == shifted["totals"]["calls"]

    yearly = store.report(365)
    assert yearly["unit"] == "month"
    assert len(yearly["periods"]) in (12, 13)
    assert sum(p["calls"] for p in yearly["periods"]) == 3
    assert (tmp_path / "usage.db").stat().st_mode & 0o777 == 0o600


@pytest.fixture
def client(tmp_path, monkeypatch):
    from mcptube import server
    from mcptube.web import routes

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "auth_enabled", False)
    monkeypatch.setattr(routes, "get_usage_store", usage.get_usage_store)
    with (
        patch.object(server, "_get_service", return_value=MagicMock()),
        TestClient(server.mcp.http_app()) as test_client,
    ):
        yield test_client


def test_report_api(client, call, prices):
    empty = client.get("/api/usage").json()
    assert empty["totals"]["calls"] == 0
    assert empty["recorded_since"] is None
    prices(1.0, 0.1, 2.0)
    call(_response())
    data = client.get("/api/usage?days=7&utc_offset=60").json()
    assert data["totals"]["calls"] == 1
    assert data["models"][0]["name"] == "any/model"
    assert data["prices"] == {"input_price": 1.0, "cached_price": 0.1, "output_price": 2.0}
    for query in ("days=0", "days=9999", "days=x", "utc_offset=9999"):
        assert client.get(f"/api/usage?{query}").status_code == 400


def test_report_is_for_administrators(client, monkeypatch):
    from mcptube.auth import AuthService, reset_login_throttle

    reset_login_throttle()
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "public_url", None)
    auth = AuthService(settings)
    assert client.get("/api/usage").status_code == 401
    for username, expected in (("admin", 200), ("member", 403)):
        user = auth.create_user(username, "password-123")
        headers = {"Authorization": f"Bearer {auth.create_token(user.id, 't')[0]}"}
        assert client.get("/api/usage", headers=headers).status_code == expected
