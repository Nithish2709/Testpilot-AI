"""Phase 4.8: Comprehensive End-to-End Execution Lifecycle Verification.

Covers the complete flow:
API Request -> Celery Dispatch -> ExecutionOrchestrationService -> ExecutionManager ->
Locust / Playwright (real offline subprocesses) -> ResultProcessingService -> DB Persistence ->
Evidence Retrieval API -> ExecutionReconciliationService.

Categories are explicitly separated:
- Category 1: Mocked/controlled E2E API + Celery + Cancellation + Failure/Recovery.
- Category 2: Real offline Locust subprocess E2E + DB persistence + metrics.
- Category 3: Real offline Playwright Chromium E2E + Evidence API retrieval & RBAC.
- Category 4: Real offline Multi-Engine (Locust + Playwright) E2E.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List
from unittest.mock import patch
import uuid
import pytest

from app.api.deps import get_evidence_store, get_execution_orchestration_service
from app.core.cache import get_cache_backend, job_store
from app.core.exceptions import ServiceUnavailableError
from app.execution.contracts import (
    BrowserAction,
    BrowserScreenshotConfig,
    BrowserStepSpec,
    DomSnapshotConfig,
    EngineTaskSpec,
    EngineType,
    LocatorStrategy,
    TextMatchMode,
    WorkflowStepSpec,
)
from app.execution.evidence_store import LocalEvidenceStore
from app.execution.locust_engine import LocustExecutionEngine
from app.execution.manager import ExecutionManager
from app.execution.playwright_engine import PlaywrightExecutionEngine
from app.models import (
    Evidence,
    PerformanceMetric,
    TestResult,
    TestRun,
)
from app.services.execution_orchestration_service import ExecutionOrchestrationService
from app.services.execution_reconciliation_service import ExecutionReconciliationService
from app.workers.tasks import execute_test_run_task

TestResult.__test__ = False
TestRun.__test__ = False

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCUST_HARNESS = REPO_ROOT / "tests" / "locust_test_harness.py"
PLAYWRIGHT_HARNESS = REPO_ROOT / "tests" / "playwright_test_harness.py"
TARGET_URL = "https://authorized-app.example.com"


def _register_and_login(client, username: str, email: str, password: str = "StrongPass123!") -> Dict[str, str]:
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"username": username, "email": email, "password": password},
    )
    assert r_reg.status_code == 201
    r_login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    token = r_login.json()["data"]["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _bootstrap_run_via_api(
    client,
    headers: Dict[str, str],
    *,
    app_type: str = "hybrid",
    test_type: str = "combined",
    virtual_users: int = 2,
    duration_seconds: int = 2,
    idem_key: str | None = None,
) -> tuple[str, str, str, str]:
    suffix = uuid.uuid4().hex[:6]
    app_resp = client.post(
        "/api/v1/applications",
        json={
            "application_name": f"E2E Target {suffix}",
            "application_url": TARGET_URL,
            "application_type": app_type,
        },
        headers=headers,
    )
    assert app_resp.status_code == 201
    app_id = app_resp.json()["data"]["application_id"]

    proj_resp = client.post(
        "/api/v1/projects",
        json={"project_name": f"E2E Project {suffix}", "application_id": app_id},
        headers=headers,
    )
    assert proj_resp.status_code == 201
    proj_id = proj_resp.json()["data"]["project_id"]

    cfg_resp = client.post(
        f"/api/v1/projects/{proj_id}/test-configurations",
        json={
            "config_name": f"E2E Config {suffix}",
            "virtual_users": virtual_users,
            "duration_seconds": duration_seconds,
            "test_type": test_type,
            "ramp_up_seconds": 0,
        },
        headers=headers,
    )
    assert cfg_resp.status_code == 201
    cfg_id = cfg_resp.json()["data"]["config_id"]

    run_headers = dict(headers)
    if idem_key:
        run_headers["Idempotency-Key"] = idem_key
    run_resp = client.post(
        "/api/v1/test-runs",
        json={"project_id": proj_id, "config_id": cfg_id},
        headers=run_headers,
    )
    assert run_resp.status_code == 202
    data = run_resp.json()["data"]
    return proj_id, cfg_id, data["test_run"]["test_run_id"], data["job"]["job_id"]


def _locust_task_spec(virtual_users: int = 2) -> EngineTaskSpec:
    return EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.LOCUST,
        virtual_users=virtual_users,
        steps=[
            WorkflowStepSpec(
                step_order=1,
                action="http_request",
                method="GET",
                target="/api/items",
                assertions=[{"type": "status_code", "expected": 200}],
            ),
        ],
    )


def _playwright_task_spec() -> EngineTaskSpec:
    return EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=1,
        steps=[
            BrowserStepSpec(
                step_id="pw-nav",
                step_order=1,
                action=BrowserAction.NAVIGATE,
                url="/",
            ),
            BrowserStepSpec(
                step_id="pw-fill-email",
                step_order=2,
                action=BrowserAction.FILL,
                locator_strategy=LocatorStrategy.LABEL,
                locator_value="Work Email",
                input_value="qa@example.com",
            ),
            BrowserStepSpec(
                step_id="pw-click-save",
                step_order=3,
                action=BrowserAction.CLICK,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#submit-btn",
            ),
            BrowserStepSpec(
                step_id="pw-assert-banner",
                step_order=4,
                action=BrowserAction.ASSERT_TEXT,
                locator_strategy=LocatorStrategy.TEST_ID,
                locator_value="status-banner",
                expected_value="Preferences Saved",
                match_mode=TextMatchMode.EXACT,
            ),
            BrowserStepSpec(
                step_id="pw-shot",
                step_order=5,
                action=BrowserAction.SCREENSHOT,
                screenshot=BrowserScreenshotConfig(full_page=False),
            ),
            BrowserStepSpec(
                step_id="pw-dom",
                step_order=6,
                action=BrowserAction.DOM_SNAPSHOT,
                dom_snapshot=DomSnapshotConfig(sensitive_patterns=["tok_live_SuperSensitive999"]),
            ),
        ],
    )


def _playwright_available() -> bool:
    eng = PlaywrightExecutionEngine(worker_entrypoint=PLAYWRIGHT_HARNESS)
    return eng.health_check().available


def _locust_available() -> bool:
    eng = LocustExecutionEngine(worker_entrypoint=LOCUST_HARNESS)
    return eng.health_check().available


# ---------------------------------------------------------------------------
# Category 1: API -> Dispatch -> Cancellation -> Failure & Recovery E2E
# ---------------------------------------------------------------------------

def test_e2e_api_auth_idempotency_queued_cancel_and_broker_failure(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    owner_headers = _register_and_login(client, f"e2e_own_{suffix}", f"e2e_own_{suffix}@testpilot.ai")
    other_headers = _register_and_login(client, f"e2e_oth_{suffix}", f"e2e_oth_{suffix}@testpilot.ai")

    # Idempotent TestRun creation returns the exact same job & run
    idem = f"idem-e2e-{suffix}"
    proj_id, cfg_id, run_id, job_id = _bootstrap_run_via_api(client, owner_headers, idem_key=idem)
    dup_resp = client.post(
        "/api/v1/test-runs",
        json={"project_id": proj_id, "config_id": cfg_id},
        headers={**owner_headers, "Idempotency-Key": idem},
    )
    assert dup_resp.status_code == 202
    assert dup_resp.json()["data"]["test_run"]["test_run_id"] == run_id
    assert dup_resp.json()["data"]["job"]["job_id"] == job_id

    # Cross-user access denied
    assert client.get(f"/api/v1/test-runs/{run_id}", headers=other_headers).status_code == 403

    # JobStore tracks queued state
    job_resp = client.get(f"/api/v1/jobs/{job_id}", headers=owner_headers)
    assert job_resp.status_code == 200
    assert job_resp.json()["data"]["status"] == "queued"

    # Cancel while queued -> idempotent, prevents Celery execution
    cancel_1 = client.post(f"/api/v1/test-runs/{run_id}/cancel", headers=owner_headers)
    assert cancel_1.status_code == 200
    assert cancel_1.json()["data"]["status"] == "cancelled"
    cancel_2 = client.post(f"/api/v1/test-runs/{run_id}/cancel", headers=owner_headers)
    assert cancel_2.status_code == 200
    assert cancel_2.json()["data"]["status"] == "cancelled"
    assert job_store.get_job(job_id)["status"] == "cancelled"

    # If Celery task fires late for the cancelled run, it skips without executing
    late_res = execute_test_run_task.run(
        job_id=job_id,
        test_run_id=run_id,
        session_override=api_db_session,
    )
    assert late_res["status"] == "cancelled"

    # Broker failure transitions TestRun to failed instead of leaving stuck queued
    with patch("app.services.platform_service.enqueue_async_job", side_effect=ServiceUnavailableError(code="BROKER_UNAVAILABLE", message="Broker down")):
        fail_resp = client.post(
            "/api/v1/test-runs",
            json={"project_id": proj_id, "config_id": cfg_id},
            headers=owner_headers,
        )
        assert fail_resp.status_code == 503


# ---------------------------------------------------------------------------
# Category 2: Real Offline Locust Subprocess E2E
# ---------------------------------------------------------------------------

def test_e2e_real_locust_subprocess_persistence_and_reconciliation(client, api_db_session, tmp_path):
    if not _locust_available():
        pytest.skip("Locust is not available in this environment.")

    suffix = uuid.uuid4().hex[:6]
    headers = _register_and_login(client, f"e2e_loc_{suffix}", f"e2e_loc_{suffix}@testpilot.ai")
    _, _, run_id_str, job_id = _bootstrap_run_via_api(
        client, headers, app_type="api", test_type="load", virtual_users=2, duration_seconds=2
    )
    run_uuid = uuid.UUID(run_id_str)

    locust_engine = LocustExecutionEngine(worker_entrypoint=LOCUST_HARNESS)
    manager = ExecutionManager(engines=[locust_engine])
    orchestrator = ExecutionOrchestrationService(manager)
    ev_store = LocalEvidenceStore(root_dir=tmp_path / "evidence")

    outcome = orchestrator.orchestrate_test_run(
        api_db_session,
        test_run_id=run_uuid,
        target_base_url=TARGET_URL,
        tasks=[_locust_task_spec(virtual_users=2)],
        evidence_store=ev_store,
        execution_timeout_seconds=30.0,
    )
    assert outcome.run_status == "completed"
    assert outcome.execution_result is not None
    assert EngineType.LOCUST in outcome.execution_result.engines_used

    # Persisted TestResult & PerformanceMetric rows readable via API
    metrics = api_db_session.query(PerformanceMetric).filter(PerformanceMetric.test_run_id == run_uuid).all()
    assert len(metrics) >= 1
    results_resp = client.get(f"/api/v1/test-runs/{run_id_str}/results", headers=headers)
    assert results_resp.status_code == 200
    assert results_resp.json()["data"]["test_run"]["status"] == "completed"

    # Reconciliation treats stale active job pointer cleanly without altering completed status
    reconciler = ExecutionReconciliationService(cache_backend=get_cache_backend(), job_store=job_store)
    rec = reconciler.reconcile_test_run(api_db_session, run_uuid)
    assert rec.run_status_after == "completed"
    assert job_store.get_job(job_id)["status"] == "completed"


# ---------------------------------------------------------------------------
# Category 3: Real Offline Playwright Chromium E2E + Evidence Retrieval API
# ---------------------------------------------------------------------------

def test_e2e_real_playwright_evidence_persistence_and_retrieval_api(client, api_db_session, tmp_path):
    if not _playwright_available():
        pytest.skip("Playwright/Chromium binary is not available in this environment.")

    suffix = uuid.uuid4().hex[:6]
    owner_headers = _register_and_login(client, f"e2e_pw_{suffix}", f"e2e_pw_{suffix}@testpilot.ai")
    other_headers = _register_and_login(client, f"e2e_pw_o_{suffix}", f"e2e_pw_o_{suffix}@testpilot.ai")
    _, _, run_id_str, _job_id = _bootstrap_run_via_api(
        client, owner_headers, app_type="web", test_type="functional", virtual_users=1, duration_seconds=10
    )
    run_uuid = uuid.UUID(run_id_str)

    ev_root = tmp_path / "pw_evidence"
    ev_store = LocalEvidenceStore(root_dir=ev_root)
    pw_engine = PlaywrightExecutionEngine(worker_entrypoint=PLAYWRIGHT_HARNESS, evidence_root_dir=ev_root)
    manager = ExecutionManager(engines=[pw_engine])
    orchestrator = ExecutionOrchestrationService(manager)

    outcome = orchestrator.orchestrate_test_run(
        api_db_session,
        test_run_id=run_uuid,
        target_base_url=TARGET_URL,
        tasks=[_playwright_task_spec()],
        evidence_store=ev_store,
        execution_timeout_seconds=60.0,
    )
    assert outcome.run_status == "completed"

    # Override API evidence store dependency to read the exact captured temp artifacts
    client.app.dependency_overrides[get_evidence_store] = lambda: ev_store
    try:
        ev_list_resp = client.get(f"/api/v1/test-runs/{run_id_str}/evidence", headers=owner_headers)
        assert ev_list_resp.status_code == 200
        ev_items = ev_list_resp.json()["data"]["items"]
        ev_types = {item["evidence_type"] for item in ev_items}
        assert "screenshot" in ev_types
        assert "dom_snapshot" in ev_types

        # Cross-user evidence access is rejected
        assert client.get(f"/api/v1/test-runs/{run_id_str}/evidence", headers=other_headers).status_code == 403

        for item in ev_items:
            eid = item["evidence_id"]
            # Metadata lookup
            meta_resp = client.get(f"/api/v1/evidence/{eid}", headers=owner_headers)
            assert meta_resp.status_code == 200
            # Cross-user metadata does not leak existence (404)
            assert client.get(f"/api/v1/evidence/{eid}", headers=other_headers).status_code == 404
            # Download content
            dl_resp = client.get(f"/api/v1/evidence/{eid}/content", headers=owner_headers)
            assert dl_resp.status_code == 200
            if item["evidence_type"] == "screenshot":
                assert dl_resp.headers["content-type"].startswith("image/png")
                assert len(dl_resp.content) > 100
            elif item["evidence_type"] == "dom_snapshot":
                body_text = dl_resp.text
                assert "pw_field_secret_888" not in body_text
                assert "tok_live_SuperSensitive999" not in body_text

        # Delete first evidence item and verify subsequent GET returns 404
        first_eid = ev_items[0]["evidence_id"]
        del_resp = client.delete(f"/api/v1/evidence/{first_eid}", headers=owner_headers)
        assert del_resp.status_code == 200
        assert client.get(f"/api/v1/evidence/{first_eid}", headers=owner_headers).status_code == 404
    finally:
        client.app.dependency_overrides.pop(get_evidence_store, None)


# ---------------------------------------------------------------------------
# Category 4: Real Offline Multi-Engine (Locust + Playwright) E2E
# ---------------------------------------------------------------------------

def test_e2e_real_multi_engine_locust_and_playwright(client, api_db_session, tmp_path):
    if not (_locust_available() and _playwright_available()):
        pytest.skip("Both Locust and Playwright/Chromium are required for multi-engine E2E verification.")

    suffix = uuid.uuid4().hex[:6]
    headers = _register_and_login(client, f"e2e_hyb_{suffix}", f"e2e_hyb_{suffix}@testpilot.ai")
    _, _, run_id_str, _job_id = _bootstrap_run_via_api(
        client, headers, app_type="hybrid", test_type="combined", virtual_users=3, duration_seconds=2
    )
    run_uuid = uuid.UUID(run_id_str)

    ev_root = tmp_path / "hybrid_evidence"
    ev_store = LocalEvidenceStore(root_dir=ev_root)
    manager = ExecutionManager(
        engines=[
            LocustExecutionEngine(worker_entrypoint=LOCUST_HARNESS),
            PlaywrightExecutionEngine(worker_entrypoint=PLAYWRIGHT_HARNESS, evidence_root_dir=ev_root),
        ]
    )
    orchestrator = ExecutionOrchestrationService(manager)

    outcome = orchestrator.orchestrate_test_run(
        api_db_session,
        test_run_id=run_uuid,
        target_base_url=TARGET_URL,
        tasks=[_locust_task_spec(virtual_users=2), _playwright_task_spec()],
        evidence_store=ev_store,
        execution_timeout_seconds=90.0,
    )
    assert outcome.run_status == "completed"
    assert set(outcome.engines_used) == {EngineType.LOCUST, EngineType.PLAYWRIGHT}

    assert api_db_session.query(TestResult).filter(TestResult.test_run_id == run_uuid).count() >= 6
    assert api_db_session.query(PerformanceMetric).filter(PerformanceMetric.test_run_id == run_uuid).count() >= 1
    assert api_db_session.query(Evidence).filter(Evidence.test_run_id == run_uuid).count() >= 2
