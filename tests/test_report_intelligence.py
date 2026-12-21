"""Phase 4.11 tests: Execution intelligence & report-generation pipeline integration."""

from datetime import datetime, timedelta, timezone
from typing import Dict
from unittest.mock import MagicMock, patch
import uuid
from app.core.cache import job_store
from app.models import (
    Application,
    PerformanceMetric,
    Project,
    Report,
    TestConfiguration,
    TestResult,
    TestRun,
)
from app.workers.tasks import generate_report_task

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False


def _register_and_login(client, username: str, email: str, password: str = "StrongPass123!") -> tuple[Dict[str, str], uuid.UUID]:
    assert client.post("/api/v1/auth/register", json={"username": username, "email": email, "password": password}).status_code == 201
    r_login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    data = r_login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["user_id"])


def _seed_project(db_session, user_id: uuid.UUID) -> tuple[Project, TestConfiguration]:
    suffix = uuid.uuid4().hex[:6]
    app_row = Application(
        application_name=f"RepApp {suffix}",
        application_url="https://example.com",
        application_type="hybrid",
        owner_id=user_id,
    )
    db_session.add(app_row)
    db_session.flush()
    proj = Project(
        user_id=user_id,
        application_id=app_row.application_id,
        project_name=f"RepProj {suffix}",
        status="active",
    )
    db_session.add(proj)
    db_session.flush()
    cfg = TestConfiguration(
        project_id=proj.project_id,
        config_name=f"RepCfg {suffix}",
        virtual_users=10,
        duration_seconds=60,
        test_type="load",
        ramp_up_seconds=5,
    )
    db_session.add(cfg)
    db_session.flush()
    db_session.commit()
    return proj, cfg


def _seed_run(db_session, proj_id: uuid.UUID, cfg_id: uuid.UUID, *, status: str = "completed") -> TestRun:
    started = datetime.now(timezone.utc) - timedelta(seconds=15)
    completed = started + timedelta(seconds=10) if status in ("completed", "failed", "cancelled") else None
    run = TestRun(
        project_id=proj_id,
        config_id=cfg_id,
        configuration_snapshot={"virtual_users": 10, "duration_seconds": 60, "test_type": "load"},
        status=status,
        started_at=started,
        completed_at=completed,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


def test_report_generation_with_and_without_baseline_and_ai_isolation(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    headers, uid = _register_and_login(client, f"rp_{suffix}", f"rp_{suffix}@testpilot.ai")
    proj, cfg = _seed_project(api_db_session, uid)
    base_run = _seed_run(api_db_session, proj.project_id, cfg.config_id)
    curr_run = _seed_run(api_db_session, proj.project_id, cfg.config_id)

    api_db_session.add_all(
        [
            PerformanceMetric(test_run_id=base_run.test_run_id, metric_name="avg_response_time", metric_value=200.0, unit="ms", labels={}),
            PerformanceMetric(test_run_id=base_run.test_run_id, metric_name="min_response_time", metric_value=150.0, unit="ms", labels={}),
            PerformanceMetric(test_run_id=curr_run.test_run_id, metric_name="avg_response_time", metric_value=400.0, unit="ms", labels={}),
            PerformanceMetric(test_run_id=curr_run.test_run_id, metric_name="min_response_time", metric_value=100.0, unit="ms", labels={}),
            TestResult(test_run_id=curr_run.test_run_id, test_name="checkout", status="passed", actual_value={"workflow_id": "wf-1", "step_id": "s1", "duration_ms": 2500.0}),
        ]
    )
    api_db_session.commit()

    # 1. Enqueue report WITH baseline via API + verify idempotency
    idem = f"idem-rep-{suffix}"
    r1 = client.post(
        f"/api/v1/test-runs/{curr_run.test_run_id}/reports",
        json={"report_type": "json", "baseline_run_id": str(base_run.test_run_id)},
        headers={**headers, "Idempotency-Key": idem},
    )
    assert r1.status_code == 202
    job_id = r1.json()["data"]["job_id"]
    r2 = client.post(
        f"/api/v1/test-runs/{curr_run.test_run_id}/reports",
        json={"report_type": "json", "baseline_run_id": str(base_run.test_run_id)},
        headers={**headers, "Idempotency-Key": idem},
    )
    assert r2.status_code == 202
    assert r2.json()["data"]["job_id"] == job_id

    # 2. Run worker task with mocked AI graph asserting it receives validated intelligence
    seen_input = {}

    class _FakeGraph:
        async def ainvoke(self, state):
            seen_input["data"] = state["execution_results"]
            return {"agent_traces": [{"agent": "report_generator", "status": "ok"}], "errors": []}

    with patch("app.workers.tasks.build_reporting_graph", return_value=_FakeGraph()):
        out = generate_report_task.run(
            job_id=job_id,
            test_run_id=str(curr_run.test_run_id),
            report_type="json",
            baseline_run_id=str(base_run.test_run_id),
            session_override=api_db_session,
        )

    assert seen_input["data"]["intelligence"]["execution_summary"]["avg_response_time_ms"] == 400.0
    assert out["intelligence"]["ai_narrative_status"] == "completed"
    assert out["intelligence"]["comparison"]["summary"]["regressions_count"] == 1
    assert out["intelligence"]["comparison"]["summary"]["improvements_count"] == 1
    assert out["intelligence"]["bottlenecks"]["total_bottlenecks"] >= 1
    assert job_store.get_job(job_id)["status"] == "completed"

    report_id = out["report_id"]
    # Backward-compatible ReportOut exposes durable snapshot metadata
    meta_resp = client.get(f"/api/v1/reports/{report_id}", headers=headers)
    assert meta_resp.status_code == 200
    assert meta_resp.json()["data"]["report_id"] == report_id
    assert meta_resp.json()["data"]["has_intelligence"] is True
    assert meta_resp.json()["data"]["intelligence_schema_version"] == "1.0"
    assert meta_resp.json()["data"]["intelligence_generated_at"] is not None

    # Clear JobStore completely — intelligence MUST still be served from PostgreSQL/DB
    job_store.cache.reset_memory()
    assert job_store.get_job(job_id) is None

    intel_resp = client.get(f"/api/v1/reports/{report_id}/intelligence", headers=headers)
    assert intel_resp.status_code == 200
    intel = intel_resp.json()["data"]
    assert intel["schema_version"] == "1.0"
    assert intel["generated_at"] is not None
    assert intel["execution_summary"]["avg_response_time_ms"] == 400.0
    assert intel["execution_summary"]["p95_response_time_ms"] == 2500.0  # From observed step duration
    assert len(intel["regressions"]) == 1
    assert intel["regressions"][0]["metric_name"] == "avg_response_time_ms"

    # Celery retry deduplication: re-running same job_id returns existing persisted snapshot
    with patch("app.workers.tasks.build_reporting_graph", return_value=_FakeGraph()):
        retry_out = generate_report_task.run(
            job_id=job_id,
            test_run_id=str(curr_run.test_run_id),
            report_type="json",
            baseline_run_id=str(base_run.test_run_id),
            session_override=api_db_session,
        )
    assert retry_out.get("deduplicated") is True
    assert retry_out["report_id"] == report_id
    assert api_db_session.query(Report).filter(Report.test_run_id == curr_run.test_run_id).count() == 1


def test_report_generation_ai_failure_fallback_and_no_baseline(api_db_session):
    suffix = uuid.uuid4().hex[:6]
    user_proj, cfg = _seed_project(
        api_db_session,
        _create_user_id(api_db_session, suffix),
    )
    run = _seed_run(api_db_session, user_proj.project_id, cfg.config_id, status="cancelled")

    class _BoomGraph:
        async def ainvoke(self, _state):
            raise RuntimeError("AI provider timeout")

    job_id = str(uuid.uuid4())
    with patch("app.workers.tasks.build_reporting_graph", return_value=_BoomGraph()):
        out = generate_report_task.run(
            job_id=job_id,
            test_run_id=str(run.test_run_id),
            report_type="summary",
            session_override=api_db_session,
        )

    assert out["intelligence"]["ai_narrative_status"] == "skipped"
    assert out["intelligence"]["comparison"] is None
    assert any("cancelled" in w.lower() for w in out["intelligence"]["data_warnings"])
    assert job_store.get_job(job_id)["status"] == "completed"


def test_report_cross_project_baseline_and_rbac_enforcement(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    owner_headers, uid = _register_and_login(client, f"rpo_{suffix}", f"rpo_{suffix}@testpilot.ai")
    other_headers, _ = _register_and_login(client, f"rpx_{suffix}", f"rpx_{suffix}@testpilot.ai")
    proj_a, cfg_a = _seed_project(api_db_session, uid)
    proj_b, cfg_b = _seed_project(api_db_session, uid)
    run_a = _seed_run(api_db_session, proj_a.project_id, cfg_a.config_id)
    run_b = _seed_run(api_db_session, proj_b.project_id, cfg_b.config_id)

    # Cross-project baseline rejected before enqueueing
    bad = client.post(
        f"/api/v1/test-runs/{run_a.test_run_id}/reports",
        json={"report_type": "html", "baseline_run_id": str(run_b.test_run_id)},
        headers=owner_headers,
    )
    assert bad.status_code == 422

    # Legacy report created directly without intelligence metadata returns 404 (never silently regenerated)
    legacy = Report(test_run_id=run_a.test_run_id, report_type="html", storage_path=f"reports/{run_a.test_run_id}/legacy.html")
    api_db_session.add(legacy)
    api_db_session.commit()
    api_db_session.refresh(legacy)

    legacy_meta = client.get(f"/api/v1/reports/{legacy.report_id}", headers=owner_headers)
    assert legacy_meta.status_code == 200
    assert legacy_meta.json()["data"]["has_intelligence"] is False
    legacy_intel = client.get(f"/api/v1/reports/{legacy.report_id}/intelligence", headers=owner_headers)
    assert legacy_intel.status_code == 404
    assert legacy_intel.json()["error"]["code"] == "INTELLIGENCE_NOT_AVAILABLE"
    assert client.get(f"/api/v1/reports/{legacy.report_id}/intelligence", headers=other_headers).status_code == 403
    assert client.get(f"/api/v1/reports/{legacy.report_id}/intelligence").status_code == 401

    # Unsupported schema version and corrupted snapshot handled cleanly
    bad_ver = Report(
        test_run_id=run_a.test_run_id,
        report_type="json",
        storage_path=f"reports/{run_a.test_run_id}/badver.json",
        intelligence_snapshot={"schema_version": "99.0"},
        intelligence_schema_version="99.0",
    )
    corrupt = Report(
        test_run_id=run_a.test_run_id,
        report_type="json",
        storage_path=f"reports/{run_a.test_run_id}/corrupt.json",
        intelligence_snapshot={"schema_version": "1.0", "bad": "shape"},
        intelligence_schema_version="1.0",
    )
    api_db_session.add_all([bad_ver, corrupt])
    api_db_session.commit()
    assert client.get(f"/api/v1/reports/{bad_ver.report_id}/intelligence", headers=owner_headers).status_code == 422
    assert client.get(f"/api/v1/reports/{corrupt.report_id}/intelligence", headers=owner_headers).status_code == 422


def _create_user_id(db_session, suffix: str) -> uuid.UUID:
    from app.models import User

    u = User(
        username=f"rpu_{suffix}",
        email=f"rpu_{suffix}@testpilot.ai",
        password_hash="hashed",
        role="developer",
    )
    db_session.add(u)
    db_session.commit()
    db_session.refresh(u)
    return u.user_id
