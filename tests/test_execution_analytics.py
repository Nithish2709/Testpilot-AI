"""Phase 4.9 tests: Execution analytics summary, workflows, endpoints, bottlenecks, and API RBAC."""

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
    User,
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


def _seed_run_for_user(
    db_session,
    user_id: uuid.UUID,
    *,
    status: str = "completed",
    duration_seconds: float = 10.0,
) -> TestRun:
    suffix = uuid.uuid4().hex[:6]
    app_row = Application(
        application_name=f"AnalyticsApp {suffix}",
        application_url="https://example.com",
        application_type="hybrid",
        owner_id=user_id,
    )
    db_session.add(app_row)
    db_session.flush()
    proj = Project(
        user_id=user_id,
        application_id=app_row.application_id,
        project_name=f"AnalyticsProj {suffix}",
        status="active",
    )
    db_session.add(proj)
    db_session.flush()
    cfg = TestConfiguration(
        project_id=proj.project_id,
        config_name=f"AnalyticsCfg {suffix}",
        virtual_users=10,
        duration_seconds=60,
        test_type="load",
        ramp_up_seconds=5,
    )
    db_session.add(cfg)
    db_session.flush()
    started = datetime.now(timezone.utc) - timedelta(seconds=duration_seconds + 5)
    completed = started + timedelta(seconds=duration_seconds) if status in ("completed", "failed", "cancelled") else None
    run = TestRun(
        project_id=proj.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 10, "duration_seconds": 60, "test_type": "load"},
        status=status,
        started_at=started,
        completed_at=completed,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


def test_analytics_summary_dedupe_units_and_missing_metrics(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    headers, uid = _register_and_login(client, f"an_{suffix}", f"an_{suffix}@testpilot.ai")
    run = _seed_run_for_user(api_db_session, uid, status="completed", duration_seconds=12.5)
    now = datetime.now(timezone.utc)

    # Duplicate request_count (older=50, newer=100) -> latest wins, 1 duplicate ignored
    api_db_session.add_all(
        [
            PerformanceMetric(
                test_run_id=run.test_run_id,
                metric_name="request_count",
                metric_value=50.0,
                unit="count",
                labels={},
                recorded_at=now - timedelta(seconds=5),
            ),
            PerformanceMetric(
                test_run_id=run.test_run_id,
                metric_name="request_count",
                metric_value=100.0,
                unit="count",
                labels={},
                recorded_at=now,
            ),
            PerformanceMetric(
                test_run_id=run.test_run_id,
                metric_name="failure_count",
                metric_value=10.0,
                unit="count",
                labels={},
                recorded_at=now,
            ),
            # Unit normalization: seconds -> ms
            PerformanceMetric(
                test_run_id=run.test_run_id,
                metric_name="avg_response_time",
                metric_value=1.25,
                unit="s",
                labels={},
                recorded_at=now,
            ),
            PerformanceMetric(
                test_run_id=run.test_run_id,
                metric_name="max_response_time",
                metric_value=5000.0,
                unit="ms",
                labels={},
                recorded_at=now,
            ),
            PerformanceMetric(
                test_run_id=run.test_run_id,
                metric_name="requests_per_second",
                metric_value=8.0,
                unit="req/s",
                labels={},
                recorded_at=now,
            ),
        ]
    )
    api_db_session.commit()

    resp = client.get(f"/api/v1/test-runs/{run.test_run_id}/analytics/summary", headers=headers)
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["duplicate_metrics_ignored"] == 1
    assert data["total_requests"] == 100
    assert data["failed_requests"] == 10
    assert data["request_failure_rate"] == 10.0
    assert data["request_success_rate"] == 90.0
    assert data["avg_response_time_ms"] == 1250.0
    assert data["max_response_time_ms"] == 5000.0
    assert data["requests_per_second"] == 8.0
    assert data["execution_duration_ms"] == 12500.0
    # Unpersisted percentiles remain None (never silently zeroed)
    assert data["p95_response_time_ms"] is None
    assert data["p99_response_time_ms"] is None
    assert "p95_response_time_ms" in data["metrics_unavailable"]


def test_analytics_workflows_endpoints_percentiles_and_pagination(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    headers, uid = _register_and_login(client, f"wf_{suffix}", f"wf_{suffix}@testpilot.ai")
    run = _seed_run_for_user(api_db_session, uid, status="completed")

    # Two workflows with explicit endpoint & latency data
    api_db_session.add_all(
        [
            TestResult(
                test_run_id=run.test_run_id,
                test_name="wf1_s1",
                status="passed",
                actual_value={"workflow_id": "wf-checkout", "step_id": "s1", "duration_ms": 100.0, "endpoint": "/api/cart", "method": "GET", "http_status": 200},
            ),
            TestResult(
                test_run_id=run.test_run_id,
                test_name="wf1_s2",
                status="passed",
                actual_value={"workflow_id": "wf-checkout", "step_id": "s2", "duration_ms": 200.0, "endpoint": "/api/cart", "method": "GET", "http_status": 200},
            ),
            TestResult(
                test_run_id=run.test_run_id,
                test_name="wf1_s3",
                status="failed",
                actual_value={"workflow_id": "wf-checkout", "step_id": "s3", "duration_ms": 2500.0, "endpoint": "/api/pay", "method": "POST", "http_status": 500, "error_category": "server_error"},
            ),
            TestResult(
                test_run_id=run.test_run_id,
                test_name="wf2_s1",
                status="skipped",
                actual_value={"workflow_id": "wf-profile", "step_id": "p1"},
            ),
        ]
    )
    api_db_session.commit()

    # Summary computes percentile fallback strictly from observed durations [100, 200, 2500]
    sum_data = client.get(f"/api/v1/test-runs/{run.test_run_id}/analytics/summary", headers=headers).json()["data"]
    assert sum_data["total_workflows"] == 2
    assert sum_data["total_executed_steps"] == 4
    assert sum_data["passed_steps"] == 2
    assert sum_data["failed_steps"] == 1
    assert sum_data["skipped_steps"] == 1
    assert sum_data["median_response_time_ms"] == 200.0
    assert sum_data["p95_response_time_ms"] == 2270.0

    # Workflow pagination (page_size=1)
    wf_p1 = client.get(f"/api/v1/test-runs/{run.test_run_id}/analytics/workflows?page=1&page_size=1", headers=headers)
    assert wf_p1.status_code == 200
    assert wf_p1.json()["data"]["pagination"]["total_items"] == 2
    assert wf_p1.json()["data"]["pagination"]["total_pages"] == 2
    assert wf_p1.json()["data"]["pagination"]["page"] == 1
    wf_item = wf_p1.json()["data"]["items"][0]
    assert wf_item["workflow_id"] == "wf-checkout"
    assert wf_item["slowest_steps"][0]["step_id"] == "s3"
    assert wf_item["frequent_failure_categories"][0]["category"] == "server_error"

    # Endpoint analytics with HTTP status distribution
    ep_resp = client.get(f"/api/v1/test-runs/{run.test_run_id}/analytics/endpoints", headers=headers)
    assert ep_resp.status_code == 200
    eps = {i["endpoint"]: i for i in ep_resp.json()["data"]["items"]}
    assert "/api/cart" in eps and eps["/api/cart"]["http_status_distribution"] == {"200": 2}
    assert "/api/pay" in eps and eps["/api/pay"]["error_rate"] == 100.0


def test_analytics_bottlenecks_thresholds_empty_and_rbac(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    owner_headers, uid = _register_and_login(client, f"bn_{suffix}", f"bn_{suffix}@testpilot.ai")
    other_headers, _ = _register_and_login(client, f"bn_o_{suffix}", f"bn_o_{suffix}@testpilot.ai")

    run_empty = _seed_run_for_user(api_db_session, uid, status="cancelled")
    empty_sum = client.get(f"/api/v1/test-runs/{run_empty.test_run_id}/analytics/summary", headers=owner_headers)
    assert empty_sum.status_code == 200
    assert empty_sum.json()["data"]["total_executed_steps"] == 0
    assert empty_sum.json()["data"]["total_requests"] is None
    assert "cancelled" in (empty_sum.json()["data"]["note"] or "").lower()

    empty_ep = client.get(f"/api/v1/test-runs/{run_empty.test_run_id}/analytics/endpoints", headers=owner_headers)
    assert empty_ep.status_code == 200
    assert empty_ep.json()["data"]["items"] == []

    # Bottlenecks with custom thresholds & severity filter
    run_bn = _seed_run_for_user(api_db_session, uid, status="completed")
    api_db_session.add_all(
        [
            PerformanceMetric(test_run_id=run_bn.test_run_id, metric_name="avg_response_time", metric_value=1500.0, unit="ms", labels={"endpoint": "/api/slow"}),
            PerformanceMetric(test_run_id=run_bn.test_run_id, metric_name="p95_response_time", metric_value=4500.0, unit="ms", labels={"endpoint": "/api/slow"}),
            PerformanceMetric(test_run_id=run_bn.test_run_id, metric_name="max_response_time", metric_value=6000.0, unit="ms", labels={"endpoint": "/api/slow"}),
            PerformanceMetric(test_run_id=run_bn.test_run_id, metric_name="failure_rate", metric_value=0.25, unit="ratio", labels={"endpoint": "/api/slow"}),
            TestResult(test_run_id=run_bn.test_run_id, test_name="slow_step", status="passed", actual_value={"step_id": "checkout_submit", "duration_ms": 3200.0}),
        ]
    )
    api_db_session.commit()

    bn_resp = client.get(
        f"/api/v1/test-runs/{run_bn.test_run_id}/analytics/bottlenecks"
        "?high_avg_response_time_ms=1000&high_p95_response_time_ms=2000&high_failure_rate_percent=5&slow_step_duration_ms=2000&high_latency_variation_ratio=3",
        headers=owner_headers,
    )
    assert bn_resp.status_code == 200
    cats = {i["category"] for i in bn_resp.json()["data"]["items"]}
    assert cats == {
        "high_response_time",
        "high_p95_latency",
        "high_failure_rate",
        "high_latency_variation",
        "slow_workflow_step",
    }

    # Unauthenticated & cross-project access rejected
    assert client.get(f"/api/v1/test-runs/{run_bn.test_run_id}/analytics/summary").status_code == 401
    assert client.get(f"/api/v1/test-runs/{run_bn.test_run_id}/analytics/summary", headers=other_headers).status_code == 403
    assert client.get(f"/api/v1/test-runs/{run_bn.test_run_id}/analytics/workflows", headers=other_headers).status_code == 403
    assert client.get(f"/api/v1/test-runs/{run_bn.test_run_id}/analytics/endpoints", headers=other_headers).status_code == 403
    assert client.get(f"/api/v1/test-runs/{run_bn.test_run_id}/analytics/bottlenecks", headers=other_headers).status_code == 403
