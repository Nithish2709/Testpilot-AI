"""Offline unit tests for Phase 5.4 Security Check Framework & Execution Contracts."""

from datetime import datetime, timezone
import threading
import time
from typing import Any, Dict, List, Optional
import uuid
import pytest
from app.core.exceptions import AuthorizationError
from app.execution.security import (
    DuplicateSecurityCheckError,
    RawTransportResponse,
    SafeSecurityHttpClient,
    SecurityAuthorizationDeniedError,
    SecurityBudgetExhaustedError,
    SecurityCheck,
    SecurityCheckCapability,
    SecurityCheckCategory,
    SecurityCheckConfigError,
    SecurityCheckConfidence,
    SecurityCheckContext,
    SecurityCheckMode,
    SecurityCheckRegistry,
    SecurityCheckRequest,
    SecurityCheckResult,
    SecurityCheckRiskLevel,
    SecurityCheckSeverity,
    SecurityCheckSpec,
    SecurityCheckStatus,
    SecurityEvidenceReference,
    SecurityExecutionManager,
    SecurityHttpSafetyError,
    SecurityHttpTransport,
    UnknownSecurityCheckError,
    UnsupportedSecurityCheckError,
    normalize_security_check_result,
)


class _OfflineMockTransport(SecurityHttpTransport):
    """Strictly offline in-memory transport (no network requests ever performed)."""

    def __init__(self, responses: Optional[Dict[str, RawTransportResponse]] = None) -> None:
        self.responses = responses or {}
        self.calls: List[Dict[str, Any]] = []
        self._lock = threading.Lock()

    def send(
        self,
        *,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        timeout_seconds: float,
    ) -> RawTransportResponse:
        with self._lock:
            self.calls.append({"method": method, "url": url, "timeout": timeout_seconds})
        return self.responses.get(
            url,
            RawTransportResponse(
                status_code=200,
                headers={"Content-Type": "text/plain", "Set-Cookie": "sid=supersecretcookie"},
                body=b"ok authorization: Bearer eyJhbGciOiJIUzI1NiJ9.secretpayload.sig",
            ),
        )


def _allow_only_example(url: str, is_redirect: bool, auth_id: uuid.UUID, project_id: uuid.UUID) -> None:
    if not url.startswith("https://staging.example.com/"):
        raise AuthorizationError(
            code="REDIRECT_OUT_OF_SCOPE" if is_redirect else "DOMAIN_OUT_OF_SCOPE",
            message="Target URL is outside approved offline test scope.",
        )


def _make_context(**overrides: Any) -> SecurityCheckContext:
    defaults: Dict[str, Any] = {
        "assessment_id": uuid.uuid4(),
        "test_run_id": uuid.uuid4(),
        "project_id": uuid.uuid4(),
        "authorization_id": uuid.uuid4(),
        "target_base_url": "https://staging.example.com/app",
        "environment": "staging",
        "allowed_domains": ["staging.example.com"],
        "allowed_ports": [443],
        "allowed_path_prefixes": ["/app"],
        "max_rps": 5,
        "max_concurrency": 2,
        "allow_destructive": False,
    }
    defaults.update(overrides)
    return SecurityCheckContext(**defaults)


class _DummyPassCheck(SecurityCheck):
    def __init__(
        self,
        check_id: str,
        category: SecurityCheckCategory = SecurityCheckCategory.MISCONFIGURATION,
        *,
        request_count: int = 1,
        request_budget: int = 5,
        timeout_seconds: float = 2.0,
        sleep_seconds: float = 0.0,
        requires_human: bool = False,
        allow_destructive: bool = False,
        required_permissions: Optional[List[str]] = None,
        concurrency_tracker: Optional[Dict[str, int]] = None,
    ) -> None:
        self._spec = SecurityCheckSpec(
            check_id=check_id,
            category=category,
            name=f"Dummy {check_id}",
            description="Offline test-only check",
            version="1.0.0",
            timeout_seconds=timeout_seconds,
            request_budget=request_budget,
            requires_human_verification=requires_human,
            mode=SecurityCheckMode.PASSIVE,
            risk_classification=SecurityCheckRiskLevel.PASSIVE,
            capabilities=[SecurityCheckCapability.HTTP_READONLY],
            allow_destructive=allow_destructive,
            required_permissions=required_permissions or [],
        )
        self._request_count = request_count
        self._sleep_seconds = sleep_seconds
        self._concurrency_tracker = concurrency_tracker
        self._lock = threading.Lock()

    @property
    def spec(self) -> SecurityCheckSpec:
        return self._spec

    def validate_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        if "invalid_flag" in config:
            raise SecurityCheckConfigError("invalid_flag is not allowed", check_id=self.spec.check_id)
        return dict(config)

    def execute(self, context, http_client, cancel_event):
        started = datetime.now(timezone.utc)
        if self._concurrency_tracker is not None:
            with self._lock:
                self._concurrency_tracker["active"] += 1
                if self._concurrency_tracker["active"] > self._concurrency_tracker["peak"]:
                    self._concurrency_tracker["peak"] = self._concurrency_tracker["active"]
        try:
            if self._sleep_seconds > 0:
                end = time.monotonic() + self._sleep_seconds
                while time.monotonic() < end:
                    if cancel_event.is_set():
                        break
                    time.sleep(0.02)
            for _ in range(self._request_count):
                http_client.get(f"{context.target_base_url}/health")
            completed = datetime.now(timezone.utc)
            return SecurityCheckResult(
                check_id=self.spec.check_id,
                check_version=self.spec.version,
                category=self.spec.category,
                status=SecurityCheckStatus.PASSED,
                severity=SecurityCheckSeverity.HIGH,  # must be stripped by normalizer on PASSED
                confidence=SecurityCheckConfidence.CONFIRMED,
                title=f"Passed {self.spec.check_id}",
                description="All offline assertions passed.",
                started_at=started,
                completed_at=completed,
                duration_ms=0.0,
            )
        finally:
            if self._concurrency_tracker is not None:
                with self._lock:
                    self._concurrency_tracker["active"] -= 1


class _ExplodingCheck(SecurityCheck):
    def __init__(self, check_id: str) -> None:
        self._spec = SecurityCheckSpec(
            check_id=check_id,
            category=SecurityCheckCategory.API_SECURITY,
            name="Exploding Dummy",
            description="Always raises to test failure isolation.",
            version="1.0.0",
        )

    @property
    def spec(self) -> SecurityCheckSpec:
        return self._spec

    def execute(self, context, http_client, cancel_event):
        raise RuntimeError("boom password=supersecretvalue123")


def test_registry_registration_duplicates_lookup_and_categories():
    registry = SecurityCheckRegistry()
    c1 = _DummyPassCheck("sec.zeta", SecurityCheckCategory.MISCONFIGURATION)
    c2 = _DummyPassCheck("sec.alpha", SecurityCheckCategory.API_SECURITY)
    c3 = _DummyPassCheck("sec.beta", SecurityCheckCategory.MISCONFIGURATION)

    registry.register(c1)
    registry.register(c2)
    registry.register(c3)

    with pytest.raises(DuplicateSecurityCheckError):
        registry.register(_DummyPassCheck("sec.alpha"))

    with pytest.raises(UnknownSecurityCheckError):
        registry.get("sec.does_not_exist")

    assert [s.check_id for s in registry.list_specs()] == ["sec.alpha", "sec.beta", "sec.zeta"]
    assert [s.check_id for s in registry.list_by_category(SecurityCheckCategory.MISCONFIGURATION)] == [
        "sec.beta",
        "sec.zeta",
    ]
    assert [c.spec.check_id for c in registry.resolve(check_ids=["sec.zeta", "sec.alpha"])] == [
        "sec.alpha",
        "sec.zeta",
    ]


def test_manager_config_validation_permissions_and_authorization_failure():
    registry = SecurityCheckRegistry()
    registry.register(_DummyPassCheck("sec.cfg"))
    registry.register(_DummyPassCheck("sec.destructive", allow_destructive=True))
    registry.register(_DummyPassCheck("sec.perm", required_permissions=["sec:admin"]))
    transport = _OfflineMockTransport()
    manager = SecurityExecutionManager(
        registry=registry,
        auth_validator=_allow_only_example,
        transport=transport,
    )

    with pytest.raises(SecurityCheckConfigError):
        manager.validate_request(
            SecurityCheckRequest(
                context=_make_context(),
                check_ids=["sec.cfg"],
                per_check_config={"sec.cfg": {"invalid_flag": True}},
            )
        )

    with pytest.raises(UnsupportedSecurityCheckError):
        manager.validate_request(
            SecurityCheckRequest(context=_make_context(allow_destructive=False), check_ids=["sec.destructive"])
        )

    with pytest.raises(UnsupportedSecurityCheckError):
        manager.validate_request(
            SecurityCheckRequest(context=_make_context(granted_permissions=[]), check_ids=["sec.perm"])
        )

    with pytest.raises(SecurityAuthorizationDeniedError):
        manager.validate_request(
            SecurityCheckRequest(
                context=_make_context(target_base_url="https://unauthorized.example.org/app"),
                check_ids=["sec.cfg"],
            )
        )


def test_manager_failure_isolation_ordering_and_secret_redaction():
    registry = SecurityCheckRegistry()
    registry.register(_DummyPassCheck("sec.a"))
    registry.register(_ExplodingCheck("sec.b"))
    registry.register(_DummyPassCheck("sec.c"))
    transport = _OfflineMockTransport()
    manager = SecurityExecutionManager(
        registry=registry,
        auth_validator=_allow_only_example,
        transport=transport,
    )

    summary = manager.execute(
        SecurityCheckRequest(
            context=_make_context(max_concurrency=2),
            check_ids=["sec.c", "sec.b", "sec.a"],
        )
    )
    assert summary.status == "partial"
    assert [r.check_id for r in summary.results] == ["sec.a", "sec.b", "sec.c"]
    assert summary.passed_count == 2
    assert summary.error_count == 1
    assert summary.total_requests_used == 2

    err_res = summary.results[1]
    assert err_res.error_category == "UNEXPECTED_CHECK_ERROR"
    assert "supersecretvalue123" not in (err_res.error_message or "")
    assert "supersecretvalue123" not in (err_res.description or "")


def test_manager_timeout_and_cancellation():
    registry = SecurityCheckRegistry()
    registry.register(_DummyPassCheck("sec.slow", timeout_seconds=0.15, sleep_seconds=1.5, request_count=0))
    registry.register(_DummyPassCheck("sec.after", request_count=0))
    transport = _OfflineMockTransport()
    manager = SecurityExecutionManager(
        registry=registry,
        auth_validator=_allow_only_example,
        transport=transport,
    )

    summary = manager.execute(
        SecurityCheckRequest(context=_make_context(max_concurrency=1), check_ids=["sec.slow"])
    )
    assert summary.status == "failed"
    assert summary.results[0].error_category == "TIMEOUT"

    # Pre-cancelled run skips all checks cleanly
    cancel_event = threading.Event()
    cancel_event.set()
    cancelled_summary = manager.execute(
        SecurityCheckRequest(context=_make_context(max_concurrency=1), check_ids=["sec.slow", "sec.after"]),
        cancel_event=cancel_event,
    )
    assert cancelled_summary.status == "cancelled"
    assert cancelled_summary.skipped_count == 2


def test_manager_concurrency_cap_and_request_budgets():
    tracker = {"active": 0, "peak": 0}
    registry = SecurityCheckRegistry()
    for idx in range(4):
        registry.register(
            _DummyPassCheck(
                f"sec.par_{idx}",
                request_count=2,
                request_budget=1,  # triggers per-check budget exhaustion on 2nd request
                sleep_seconds=0.05,
                concurrency_tracker=tracker,
            )
        )
    transport = _OfflineMockTransport()
    manager = SecurityExecutionManager(
        registry=registry,
        auth_validator=_allow_only_example,
        transport=transport,
    )

    summary = manager.execute(
        SecurityCheckRequest(context=_make_context(max_concurrency=2), global_request_budget=3)
    )
    assert tracker["peak"] <= 2
    assert summary.error_count == 4
    assert all(r.error_category == "BUDGET_EXHAUSTED" for r in summary.results)
    assert summary.total_requests_used <= 3


def test_safe_http_client_blocks_redirects_destructive_methods_and_redacts():
    transport = _OfflineMockTransport(
        responses={
            "https://staging.example.com/app/redirect": RawTransportResponse(
                status_code=302,
                headers={"Location": "https://evil.example.net/steal"},
            ),
            "https://staging.example.com/app/ok": RawTransportResponse(
                status_code=200,
                headers={"Set-Cookie": "session=rawsecret", "X-Info": "clean"},
                body=b"token=rawbodysecret123",
            ),
        }
    )
    client = SafeSecurityHttpClient(
        authorization_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        auth_validator=_allow_only_example,
        transport=transport,
        request_budget=2,
        allow_destructive=False,
    )

    with pytest.raises(SecurityHttpSafetyError):
        client.request("DELETE", "https://staging.example.com/app/ok")

    with pytest.raises(SecurityAuthorizationDeniedError):
        client.get("https://staging.example.com/app/redirect", follow_redirects=True)

    resp = client.get("https://staging.example.com/app/ok")
    assert resp.headers["Set-Cookie"] == "[REDACTED]"
    assert "rawbodysecret123" not in resp.body_preview

    # Budget of 2 is now exhausted (redirect hop 0 + /ok)
    with pytest.raises(SecurityBudgetExhaustedError):
        client.get("https://staging.example.com/app/ok")


def test_result_normalization_and_evidence_path_safety():
    spec = SecurityCheckSpec(
        check_id="sec.norm",
        category=SecurityCheckCategory.XSS,
        name="Norm Check",
        description="Checks normalization invariants",
        requires_human_verification=True,
    )
    now = datetime.now(timezone.utc)
    raw = SecurityCheckResult(
        check_id="spoofed.id",
        check_version="9.9.9",
        category=SecurityCheckCategory.CSRF,
        status=SecurityCheckStatus.INCONCLUSIVE,
        severity=SecurityCheckSeverity.MEDIUM,
        confidence=SecurityCheckConfidence.CONFIRMED,
        title="Possible reflection api_key=sk_test_1234567890abcdef",
        description="Bearer eyJhbGciOiJIUzI1NiJ9.abc.def",
        started_at=now,
        completed_at=now,
        duration_ms=0.0,
        evidence_references=[
            SecurityEvidenceReference(
                evidence_type="http_trace",
                description="Trace token=secretvalue",
                storage_ref="runs/safe_trace.json",
                metadata={"header": "password=mysecret"},
            )
        ],
    )
    norm = normalize_security_check_result(raw, spec=spec, requests_used=3)
    assert norm.check_id == "sec.norm"
    assert norm.check_version == "1.0.0"
    assert norm.category == SecurityCheckCategory.XSS
    assert norm.confidence == SecurityCheckConfidence.TENTATIVE  # inconclusive cannot be confirmed
    assert norm.requires_human_verification is True
    assert norm.requests_used == 3
    assert "sk_test_1234567890abcdef" not in norm.title
    assert "eyJhbGciOiJIUzI1NiJ9" not in norm.description
    assert "secretvalue" not in norm.evidence_references[0].description

    with pytest.raises(ValueError):
        SecurityEvidenceReference(
            evidence_type="http_trace",
            description="Unsafe traversal",
            storage_ref="../../etc/passwd",
        )
