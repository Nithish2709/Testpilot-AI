"""Phase 4.10 tests: Historical TestRun comparison and deterministic regression detection."""

from datetime import datetime, timedelta, timezone
from typing import Dict
import uuid
from app.models import (
    Application,
    PerformanceMetric,
    Project,
    TestConfiguration,
    TestResult,
    TestRun,
)

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False


def _register_and_login(client, username: str, email: str, password: str = "StrongPass123!") -> tuple[Dict[str, str], uuid.UUID]:
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"username": username, "email": email, "password": password},
    )
    assert r_reg.status_code == 201
    r_login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    data = r_login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["user_id"])


def _seed_project(db_session, user_id: uuid.UUID) -> tuple[Project, TestConfiguration]:
    suffix = uuid.uuid4().hex[:6]
    app_row = Application(
        application_name=f"CmpApp {suffix}",
        application_url="https://example.com",
        application_type="hybrid",
        owner_id=user_id,
    )
    db_session.add(app_row)
    db_session.flush()
    proj = Project(
        user_id=user_id,
        application_id=app_row.application_id,
        project_name=f"CmpProj {suffix}",
        status="active",
    )
    db_session.add(proj)
    db_session.flush()
    cfg = TestConfiguration(
        project_id=proj.project_id,
        config_name=f"CmpCfg {suffix}",
        virtual_users=10,
        duration_seconds=60,
        test_type="load",
        ramp_up_seconds=5,
    )
    db_session.add(cfg)
    db_session.flush()
    db_session.commit()
    return proj, cfg


def _seed_run(
    db_session,
    proj_id: uuid.UUID,
    cfg_id: uuid.UUID,
    *,
    status: str = "completed",
    duration_seconds: float = 10.0,
) -> TestRun:
    started = datetime.now(timezone.utc) - timedelta(seconds=duration_seconds + 5)
    completed = started + timedelta(seconds=duration_seconds) if status in ("completed", "failed", "cancelled") else None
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


def test_comparison_identical_runs_and_empty_runs(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    headers, uid = _register_and_login(client, f"cmp_id_{suffix}", f"cmp_id_{suffix}@testpilot.ai")
    proj, cfg = _seed_project(api_db_session, uid)
    base_run = _seed_run(api_db_session, proj.project_id, cfg.config_id)
    curr_run = _seed_run(api_db_session, proj.project_id, cfg.config_id)

    for r in (base_run, curr_run):
        api_db_session.add_all(
            [
                PerformanceMetric(test_run_id=r.test_run_id, metric_name="avg_response_time", metric_value=200.0, unit="ms", labels={}),
                PerformanceMetric(test_run_id=r.test_run_id, metric_name="requests_per_second", metric_value=50.0, unit="req/s", labels={}),
                PerformanceMetric(test_run_id=r.test_run_id, metric_name="failure_rate", metric_value=0.0, unit="ratio", labels={}),
            ]
        )
    api_db_session.commit()

    resp = client.get(f"/api/v1/test-runs/{curr_run.test_run_id}/comparisons/{base_run.test_run_id}", headers=headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["summary"]["regressions_count"] == 0
    assert data["summary"]["improvements_count"] == 0
    assert data["summary"]["overall_assessment"] == "stable"

    # Empty runs -> insufficient_data
    empty_a = _seed_run(api_db_session, proj.project_id, cfg.config_id, status="queued")
    empty_b = _seed_run(api_db_session, proj.project_id, cfg.config_id, status="cancelled")
    e_resp = client.get(f"/api/v1/test-runs/{empty_b.test_run_id}/comparisons/{empty_a.test_run_id}", headers=headers)
    assert e_resp.status_code == 200
    e_data = e_resp.json()["data"]
    assert len(e_data["warnings"]) == 2
    assert e_data["regressions"] == []


def test_comparison_regressions_improvements_units_dedupe_and_thresholds(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    headers, uid = _register_and_login(client, f"cmp_rg_{suffix}", f"cmp_rg_{suffix}@testpilot.ai")
    proj, cfg = _seed_project(api_db_session, uid)
    base_run = _seed_run(api_db_session, proj.project_id, cfg.config_id, duration_seconds=10.0)
    curr_run = _seed_run(api_db_session, proj.project_id, cfg.config_id, duration_seconds=10.0)
    now = datetime.now(timezone.utc)

    # Baseline uses seconds (0.5 s = 500 ms), plus duplicate avg_response_time (older ignored)
    api_db_session.add_all(
        [
            PerformanceMetric(test_run_id=base_run.test_run_id, metric_name="avg_response_time", metric_value=1.0, unit="s", labels={}, recorded_at=now - timedelta(seconds=10)),
            PerformanceMetric(test_run_id=base_run.test_run_id, metric_name="avg_response_time", metric_value=0.5, unit="s", labels={}, recorded_at=now),
            PerformanceMetric(test_run_id=base_run.test_run_id, metric_name="p95_response_time", metric_value=1000.0, unit="ms", labels={}),
            PerformanceMetric(test_run_id=base_run.test_run_id, metric_name="requests_per_second", metric_value=100.0, unit="req/s", labels={}),
            PerformanceMetric(test_run_id=base_run.test_run_id, metric_name="failure_rate", metric_value=0.0, unit="ratio", labels={}),
            PerformanceMetric(test_run_id=base_run.test_run_id, metric_name="min_response_time", metric_value=200.0, unit="ms", labels={}),
            TestResult(test_run_id=base_run.test_run_id, test_name="login", status="passed"),
        ]
    )
    # Current: avg regressed (500->650 ms, +30%), p95 regressed (1000->1250, +25%),
    # throughput regressed (100->70, -30%), failure rate regressed (0->5%, +5 pp),
    # min_response_time IMPROVED (200->100, -50%), functional failed_steps increased (0->1)
    api_db_session.add_all(
        [
            PerformanceMetric(test_run_id=curr_run.test_run_id, metric_name="avg_response_time", metric_value=650.0, unit="ms", labels={}),
            PerformanceMetric(test_run_id=curr_run.test_run_id, metric_name="p95_response_time", metric_value=1250.0, unit="ms", labels={}),
            PerformanceMetric(test_run_id=curr_run.test_run_id, metric_name="requests_per_second", metric_value=70.0, unit="req/s", labels={}),
            PerformanceMetric(test_run_id=curr_run.test_run_id, metric_name="failure_rate", metric_value=5.0, unit="percent", labels={}),
            PerformanceMetric(test_run_id=curr_run.test_run_id, metric_name="min_response_time", metric_value=100.0, unit="ms", labels={}),
            TestResult(test_run_id=curr_run.test_run_id, test_name="login", status="failed"),
        ]
    )
    api_db_session.commit()

    resp = client.get(f"/api/v1/test-runs/{curr_run.test_run_id}/comparisons/{base_run.test_run_id}", headers=headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    by_name = {m["metric_name"]: m for m in data["metrics"]}

    assert by_name["avg_response_time_ms"]["baseline_value"] == 500.0
    assert by_name["avg_response_time_ms"]["classification"] == "regression"
    assert by_name["avg_response_time_ms"]["percentage_diff"] == 30.0
    assert by_name["p95_response_time_ms"]["classification"] == "regression"
    assert by_name["requests_per_second"]["classification"] == "regression"
    # Zero baseline failure_rate -> percentage_diff is None (no division by zero!)
    assert by_name["request_failure_rate"]["percentage_diff"] is None
    assert by_name["request_failure_rate"]["classification"] == "regression"
    assert by_name["min_response_time_ms"]["classification"] == "improvement"
    assert by_name["failed_steps"]["classification"] == "regression"
    # Missing metric stays insufficient_data
    assert by_name["total_requests"]["classification"] == "insufficient_data"
    assert data["summary"]["overall_assessment"] == "regressed"

    # Dedicated regressions endpoint + threshold boundary override
    reg_resp = client.get(
        f"/api/v1/test-runs/{curr_run.test_run_id}/regressions/{base_run.test_run_id}"
        "?response_time_increase_percent=30&p95_increase_percent=25",
        headers=headers,
    )
    assert reg_resp.status_code == 200
    reg_names = {f["metric_name"] for f in reg_resp.json()["data"]}
    # Strict '>' boundary: +30% does NOT trigger at threshold=30, +25% does NOT trigger at threshold=25
    assert "avg_response_time_ms" not in reg_names
    assert "p95_response_time_ms" not in reg_names
    assert "requests_per_second" in reg_names


def test_comparison_cross_project_and_auth_enforcement(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    owner_headers, uid = _register_and_login(client, f"cmp_ow_{suffix}", f"cmp_ow_{suffix}@testpilot.ai")
    other_headers, _ = _register_and_login(client, f"cmp_ot_{suffix}", f"cmp_ot_{suffix}@testpilot.ai")
    proj_a, cfg_a = _seed_project(api_db_session, uid)
    proj_b, cfg_b = _seed_project(api_db_session, uid)
    run_a = _seed_run(api_db_session, proj_a.project_id, cfg_a.config_id)
    run_a2 = _seed_run(api_db_session, proj_a.project_id, cfg_a.config_id)
    run_b = _seed_run(api_db_session, proj_b.project_id, cfg_b.config_id)

    # Different projects owned by same user -> rejected (422 CROSS_PROJECT_COMPARISON)
    cross_proj = client.get(
        f"/api/v1/test-runs/{run_b.test_run_id}/comparisons/{run_a.test_run_id}",
        headers=owner_headers,
    )
    assert cross_proj.status_code == 422

    # Unauthenticated -> 401
    assert client.get(f"/api/v1/test-runs/{run_a2.test_run_id}/comparisons/{run_a.test_run_id}").status_code == 401
    assert client.get(f"/api/v1/test-runs/{run_a2.test_run_id}/regressions/{run_a.test_run_id}").status_code == 401

    # Other user -> 403
    assert client.get(f"/api/v1/test-runs/{run_a2.test_run_id}/comparisons/{run_a.test_run_id}", headers=other_headers).status_code == 403
    assert client.get(f"/api/v1/test-runs/{run_a2.test_run_id}/regressions/{run_a.test_run_id}", headers=other_headers).status_code == 403
