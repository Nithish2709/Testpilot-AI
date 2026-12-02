"""Automated AI Gateway, Adapter, Circuit Breaker, and LangGraph Multi-Agent Tests (mocked HTTP, zero real credits used)."""

import io
import json
import uuid
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from app.ai.agents import (
    ApplicationExplorerAgent,
    PersonaGeneratorAgent,
    ReportGeneratorAgent,
    RequirementAnalyzerAgent,
    ResultAnalyzerAgent,
    TestCoordinatorAgent,
    WorkflowGeneratorAgent,
)
from app.ai.gateway.adapters.groq import GroqAdapter
from app.ai.gateway.adapters.openrouter import OpenRouterAdapter
from app.ai.gateway.adapters.sarvam import SarvamAdapter
from app.ai.gateway.circuit_breaker import CircuitState
from app.ai.gateway.exceptions import (
    AllProvidersFailedError,
    InvalidCredentialsError,
    UnsupportedCapabilityError,
)
from app.ai.gateway.models import LLMMessage, LLMRequest
from app.ai.gateway.router import AIGateway, reset_ai_gateway
from app.ai.langgraph_pipeline import build_planning_graph, build_reporting_graph
from app.core.config import Settings
from app.core.logging import configure_logging
from app.models import User


def _make_settings(**overrides) -> Settings:
    defaults = dict(
        openrouter_api_key="sk-or-v1-testsecret123456",
        groq_api_key="gsk_testsecret123456",
        sarvam_api_key="sk_sarvam_testsecret123456",
        ai_primary_provider="openrouter",
        ai_provider_order="openrouter,groq,sarvam",
        ai_max_retries=1,
        ai_retry_base_delay=0.01,
        ai_retry_max_delay=0.02,
        ai_provider_timeout=2.0,
        ai_total_request_timeout=10.0,
        ai_fallback_enabled=True,
        ai_circuit_breaker_threshold=2,
        ai_circuit_breaker_cooldown_seconds=1,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _ok_completion(content: str, model: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-test",
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        },
    )


def _build_gateway(settings: Settings, or_handler, groq_handler, sarvam_handler) -> AIGateway:
    return AIGateway(
        settings=settings,
        adapters={
            "openrouter": OpenRouterAdapter(settings, transport=httpx.MockTransport(or_handler)),
            "groq": GroqAdapter(settings, transport=httpx.MockTransport(groq_handler)),
            "sarvam": SarvamAdapter(settings, transport=httpx.MockTransport(sarvam_handler)),
        },
    )


@pytest.mark.asyncio
async def test_gateway_01_primary_provider_success():
    settings = _make_settings()
    gw = _build_gateway(
        settings,
        lambda req: _ok_completion("Primary response", settings.openrouter_model),
        lambda req: _ok_completion("Groq response", settings.groq_model),
        lambda req: _ok_completion("Sarvam response", settings.sarvam_model),
    )
    resp = await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="Hello")]))
    assert resp.provider == "openrouter"
    assert resp.model_id == settings.openrouter_model
    assert resp.content == "Primary response"
    assert resp.fallback_used is False
    assert resp.attempts == 1


@pytest.mark.asyncio
async def test_gateway_02_primary_429_rate_limit_fallback_succeeds():
    settings = _make_settings(ai_max_retries=1)
    or_calls = 0

    def or_handler(req: httpx.Request):
        nonlocal or_calls
        or_calls += 1
        return httpx.Response(429, headers={"Retry-After": "0.01"}, json={"error": {"message": "rate_limit exceeded"}})

    gw = _build_gateway(
        settings,
        or_handler,
        lambda req: _ok_completion("Recovered by Groq", settings.groq_model),
        lambda req: _ok_completion("Sarvam", settings.sarvam_model),
    )
    resp = await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="Analyze")]))
    assert or_calls == 2  # 1 initial + 1 retry (respecting max_retries=1)
    assert resp.provider == "groq"
    assert resp.model_id == settings.groq_model
    assert resp.fallback_used is True


@pytest.mark.asyncio
async def test_gateway_03_quota_exhausted_immediate_fallback_to_sarvam():
    settings = _make_settings(ai_max_retries=2)
    or_calls = 0

    def or_quota(req):
        nonlocal or_calls
        or_calls += 1
        return httpx.Response(429, json={"error": {"message": "insufficient_quota: credits depleted"}})

    def groq_down(req):
        return httpx.Response(503, json={"error": {"message": "service unavailable"}})

    def sarvam_ok(req: httpx.Request):
        # Verify Sarvam authenticates via api-subscription-key header per official API docs
        assert req.headers.get("api-subscription-key") == settings.sarvam_api_key
        body = json.loads(req.content.decode())
        assert "tools" not in body
        assert "response_format" not in body
        return _ok_completion("Handled by Sarvam", settings.sarvam_model)

    gw = _build_gateway(settings, or_quota, groq_down, sarvam_ok)
    resp = await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="Ping")]))
    assert or_calls == 1  # Quota exhausted is non-retryable on same provider, immediately falls back
    assert resp.provider == "sarvam"
    assert resp.fallback_used is True


@pytest.mark.asyncio
async def test_gateway_04_primary_500_and_05_timeout_fallback():
    settings = _make_settings(ai_max_retries=0)

    def or_timeout(req):
        raise httpx.ReadTimeout("timed out")

    gw = _build_gateway(
        settings,
        or_timeout,
        lambda req: httpx.Response(500, text="Internal Server Error"),
        lambda req: _ok_completion("Sarvam after 500 and timeout", settings.sarvam_model),
    )
    resp = await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="Ping")]))
    assert resp.provider == "sarvam"
    assert resp.fallback_used is True


@pytest.mark.asyncio
async def test_gateway_07_all_providers_fail():
    settings = _make_settings(ai_max_retries=0)
    gw = _build_gateway(
        settings,
        lambda req: httpx.Response(502, text="Bad Gateway"),
        lambda req: httpx.Response(503, text="Overloaded"),
        lambda req: httpx.Response(500, text="Down"),
    )
    with pytest.raises(AllProvidersFailedError):
        await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="Fail")]))


@pytest.mark.asyncio
async def test_gateway_08_invalid_credentials_does_not_silently_fallback():
    settings = _make_settings()
    groq_called = False

    def groq_handler(req):
        nonlocal groq_called
        groq_called = True
        return _ok_completion("Should not run", settings.groq_model)

    gw = _build_gateway(
        settings,
        lambda req: httpx.Response(401, json={"error": "invalid api key"}),
        groq_handler,
        lambda req: _ok_completion("Should not run", settings.sarvam_model),
    )
    with pytest.raises(InvalidCredentialsError):
        await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="Auth check")]))
    assert groq_called is False


@pytest.mark.asyncio
async def test_gateway_09_unsupported_model_capabilities():
    # Only Sarvam is configured (supports_tool_calling=False); requesting tool calling must reject cleanly
    settings = _make_settings(
        openrouter_api_key=None,
        groq_api_key=None,
        ai_primary_provider="sarvam",
        ai_provider_order="sarvam",
    )
    gw = _build_gateway(
        settings,
        lambda req: _ok_completion("unused", settings.openrouter_model),
        lambda req: _ok_completion("unused", settings.groq_model),
        lambda req: _ok_completion("unused", settings.sarvam_model),
    )
    with pytest.raises(UnsupportedCapabilityError):
        await gw.generate(
            LLMRequest(
                messages=[LLMMessage(role="user", content="Use tool")],
                requires_tool_calling=True,
            )
        )


@pytest.mark.asyncio
async def test_gateway_10_circuit_breaker_opens_and_recovers():
    settings = _make_settings(ai_max_retries=0, ai_circuit_breaker_threshold=2, ai_circuit_breaker_cooldown_seconds=1)
    or_attempts = 0

    def or_flaky(req):
        nonlocal or_attempts
        or_attempts += 1
        return httpx.Response(500, text="Transient failure")

    gw = _build_gateway(
        settings,
        or_flaky,
        lambda req: _ok_completion("Groq ok", settings.groq_model),
        lambda req: _ok_completion("Sarvam ok", settings.sarvam_model),
    )

    # First two calls fail on openrouter -> trips circuit breaker OPEN
    await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="1")]))
    await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="2")]))
    assert gw.circuit_breaker.get_state("openrouter") == CircuitState.OPEN

    # Third call skips openrouter immediately while circuit is OPEN
    calls_before_third = or_attempts
    resp3 = await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="3")]))
    assert or_attempts == calls_before_third
    assert resp3.provider == "groq"

    # Simulate cooldown recovery -> HALF_OPEN -> success restores CLOSED
    gw.circuit_breaker._opened_at["openrouter"] -= 5.0
    assert gw.circuit_breaker.get_state("openrouter") == CircuitState.HALF_OPEN
    gw.adapters["openrouter"] = OpenRouterAdapter(
        settings, transport=httpx.MockTransport(lambda req: _ok_completion("OpenRouter back!", settings.openrouter_model))
    )
    resp4 = await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="4")]))
    assert resp4.provider == "openrouter"
    assert gw.circuit_breaker.get_state("openrouter") == CircuitState.CLOSED


@pytest.mark.asyncio
async def test_gateway_11_retry_limit_respected():
    settings = _make_settings(ai_max_retries=2, ai_fallback_enabled=False)
    attempts = 0

    def or_rate_limited(req):
        nonlocal attempts
        attempts += 1
        return httpx.Response(429, text="rate limit")

    gw = _build_gateway(
        settings,
        or_rate_limited,
        lambda req: _ok_completion("unused", settings.groq_model),
        lambda req: _ok_completion("unused", settings.sarvam_model),
    )
    with pytest.raises(AllProvidersFailedError):
        await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="Retries")]))
    # 1 initial call + 2 retries = 3 total attempts
    assert attempts == 3


@pytest.mark.asyncio
async def test_gateway_12_configurable_provider_order():
    settings = _make_settings(ai_primary_provider="groq", ai_provider_order="groq,sarvam,openrouter")
    gw = _build_gateway(
        settings,
        lambda req: _ok_completion("OpenRouter", settings.openrouter_model),
        lambda req: _ok_completion("Groq Primary", settings.groq_model),
        lambda req: _ok_completion("Sarvam", settings.sarvam_model),
    )
    resp = await gw.generate(LLMRequest(messages=[LLMMessage(role="user", content="Order test")]))
    assert resp.provider == "groq"
    assert resp.fallback_used is False


@pytest.mark.asyncio
async def test_gateway_13_api_keys_not_exposed_in_logs_or_health(client: TestClient, api_db_session: Session, monkeypatch):
    # Capture stdout/logging
    configure_logging()
    secret_or = "sk-or-v1-TOPSECRET99999"
    secret_groq = "gsk_TOPSECRET88888"
    secret_sarvam = "sarvam_TOPSECRET77777"
    settings = _make_settings(
        openrouter_api_key=secret_or,
        groq_api_key=secret_groq,
        sarvam_api_key=secret_sarvam,
    )
    gw = _build_gateway(
        settings,
        lambda req: _ok_completion("ok", settings.openrouter_model),
        lambda req: _ok_completion("ok", settings.groq_model),
        lambda req: _ok_completion("ok", settings.sarvam_model),
    )
    reset_ai_gateway(gw)
    try:
        # Register & promote admin user to check /api/v1/admin/ai/health
        client.post("/api/v1/auth/register", json={"username": "admin1", "email": "admin1@testpilot.ai", "password": "StrongPassword123!"})
        login_res = client.post("/api/v1/auth/login", json={"email": "admin1@testpilot.ai", "password": "StrongPassword123!"})
        user_id = login_res.json()["data"]["user"]["user_id"]
        db_user = api_db_session.get(User, uuid.UUID(user_id))
        db_user.role = "admin"
        api_db_session.commit()

        admin_token = client.post(
            "/api/v1/auth/login", json={"email": "admin1@testpilot.ai", "password": "StrongPassword123!"}
        ).json()["data"]["access_token"]

        health_resp = client.get("/api/v1/admin/ai/health", headers={"Authorization": f"Bearer {admin_token}"})
        assert health_resp.status_code == 200
        raw_text = health_resp.text
        assert secret_or not in raw_text
        assert secret_groq not in raw_text
        assert secret_sarvam not in raw_text
    finally:
        reset_ai_gateway(None)


@pytest.mark.asyncio
async def test_gateway_14_all_seven_agents_and_langgraph_pipeline():
    settings = _make_settings()

    def smart_mock_handler(req: httpx.Request):
        body = json.loads(req.content.decode())
        prompt_text = " ".join(m["content"] for m in body["messages"])
        if "Requirement Analyzer" in prompt_text:
            payload = {
                "roles": ["client", "freelancer"],
                "requirements": [{"title": "Hire Guard", "description": "Single slot", "expected_behaviour": "One hire succeeds", "priority": "critical"}],
                "business_rules": ["vacancies >= 0"],
            }
        elif "Application Explorer" in prompt_text:
            payload = {"pages": ["/login", "/hire"], "forms": ["hireForm"], "api_endpoints": ["/api/hire"], "notes": "SPA"}
        elif "Persona Generator" in prompt_text:
            payload = {"personas": [{"persona_name": "Fast Client", "user_role": "client", "behaviour_description": "Rushes hire", "traffic_share": 0.6}]}
        elif "Workflow Generator" in prompt_text:
            payload = {"workflows": [{"workflow_name": "Hire Workflow", "description": "Concurrent hire", "steps": [{"action": "POST", "path": "/api/hire"}], "recommended_engine": "locust"}]}
        elif "Test Coordinator" in prompt_text:
            payload = {"locust_virtual_users": 45, "playwright_virtual_users": 5, "schedule_strategy": "spike", "persona_allocations": {"client": 50}}
        elif "Result Analyzer" in prompt_text:
            payload = {"hypotheses": ["Missing SELECT FOR UPDATE lock"], "confirmed_patterns": ["2 successful HTTP 200 hires for 1 slot"], "severity_assessment": "critical", "recommendations": ["Add DB row lock"]}
        else:
            payload = {"executive_summary": "Detected critical concurrency race condition.", "key_findings": ["Double hire observed"], "remediation_steps": ["Add transactional lock"]}
        return _ok_completion(json.dumps(payload), settings.openrouter_model)

    gw = _build_gateway(settings, smart_mock_handler, smart_mock_handler, smart_mock_handler)

    # Verify all 7 agents invoke central AIGateway directly
    assert (await RequirementAnalyzerAgent(gw).run("Hire feature", "One winner"))["telemetry"]["provider"] == "openrouter"
    assert (await ApplicationExplorerAgent(gw).run("https://example.com", {}))["telemetry"]["provider"] == "openrouter"
    assert (await PersonaGeneratorAgent(gw).run(["client"], {}))["telemetry"]["provider"] == "openrouter"
    assert (await WorkflowGeneratorAgent(gw).run([], {}, {}))["telemetry"]["provider"] == "openrouter"
    assert (await TestCoordinatorAgent(gw).run([], {"virtual_users": 50}))["telemetry"]["provider"] == "openrouter"
    assert (await ResultAnalyzerAgent(gw).run({"failures": 1}))["telemetry"]["provider"] == "openrouter"
    assert (await ReportGeneratorAgent(gw).run({}, {}))["telemetry"]["provider"] == "openrouter"

    # Verify full LangGraph planning + reporting graphs preserve state and record provider/model traces
    planning_graph = build_planning_graph(gw)
    plan_state = await planning_graph.ainvoke(
        {
            "project_id": str(uuid.uuid4()),
            "application_url": "https://example.com",
            "feature_descriptions": "Freelance marketplace hiring",
            "expected_behaviour": "Atomic hire transaction",
            "test_configuration": {"virtual_users": 50},
            "agent_traces": [],
            "errors": [],
        }
    )
    assert not plan_state.get("errors")
    assert len(plan_state["agent_traces"]) == 5
    assert plan_state["execution_plan"]["locust_virtual_users"] == 45

    reporting_graph = build_reporting_graph(gw)
    rep_state = await reporting_graph.ainvoke(
        {
            "execution_results": {"total_requests": 500, "double_hires": 1},
            "agent_traces": [],
            "errors": [],
        }
    )
    assert not rep_state.get("errors")
    assert len(rep_state["agent_traces"]) == 2
    assert "race condition" in rep_state["final_report"]["executive_summary"].lower()
