"""Automated REST API integration tests for Stage 7 endpoints."""

import uuid
from fastapi.testclient import TestClient


def _register_and_login(client: TestClient, username: str, email: str, password: str = "StrongPass123!"):
    r_reg = client.post(
        "/api/v1/auth/register",
        json={"username": username, "email": email, "password": password},
    )
    assert r_reg.status_code == 201
    r_login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    body = r_login.json()["data"]
    return body["access_token"], body["refresh_token"], body["user"]


def test_api_application_registration_and_project_lifecycle(client: TestClient):
    token, _, _ = _register_and_login(client, "dev1", "dev1@testpilot.ai")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Register TargetApplication separately
    app_resp = client.post(
        "/api/v1/applications",
        json={
            "application_name": "E-Commerce API",
            "application_url": "https://shop.example.com",
            "application_type": "hybrid",
        },
        headers=headers,
    )
    assert app_resp.status_code == 201
    app_data = app_resp.json()["data"]
    app_id = app_data["application_id"]

    # 2. Create two projects targeting the same application (1 Project -> 1 App)
    p1 = client.post(
        "/api/v1/projects",
        json={"application_id": app_id, "project_name": "Alpha Functional", "description": "Smoke tests"},
        headers=headers,
    )
    p2 = client.post(
        "/api/v1/projects",
        json={"application_id": app_id, "project_name": "Beta Load", "description": "Stress tests"},
        headers=headers,
    )
    assert p1.status_code == 201
    assert p2.status_code == 201
    p1_id = p1.json()["data"]["project_id"]
    assert p1.json()["data"]["application_id"] == app_id

    # 3. Retrieve project
    get_resp = client.get(f"/api/v1/projects/{p1_id}", headers=headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["data"]["project_name"] == "Alpha Functional"


def test_api_pagination_filtering_sorting(client: TestClient):
    token, _, _ = _register_and_login(client, "pager", "pager@testpilot.ai")
    headers = {"Authorization": f"Bearer {token}"}

    app_id = client.post(
        "/api/v1/applications",
        json={"application_name": "Target App", "application_url": "https://api.example.org", "application_type": "api"},
        headers=headers,
    ).json()["data"]["application_id"]

    for name in ["Zulu Project", "Alpha Project", "Mango Project"]:
        client.post("/api/v1/projects", json={"application_id": app_id, "project_name": name}, headers=headers)

    # Sort ascending by project_name, paginate size=2
    page1 = client.get(
        "/api/v1/projects?page=1&page_size=2&sort_by=project_name&sort_order=asc",
        headers=headers,
    )
    assert page1.status_code == 200
    data = page1.json()["data"]
    assert data["pagination"]["total_items"] == 3
    assert data["pagination"]["total_pages"] == 2
    assert [p["project_name"] for p in data["items"]] == ["Alpha Project", "Mango Project"]

    # Search filter
    filtered = client.get("/api/v1/projects?search=Zulu", headers=headers)
    assert filtered.status_code == 200
    assert len(filtered.json()["data"]["items"]) == 1


def test_api_idempotency_key_prevents_duplicates(client: TestClient):
    token, _, _ = _register_and_login(client, "idemp", "idemp@testpilot.ai")
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "create-app-key-001"}

    payload = {"application_name": "Unique App", "application_url": "https://unique.example.com", "application_type": "web"}
    r1 = client.post("/api/v1/applications", json=payload, headers=headers)
    r2 = client.post("/api/v1/applications", json=payload, headers=headers)

    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["data"]["application_id"] == r2.json()["data"]["application_id"]

    listing = client.get("/api/v1/applications", headers={"Authorization": f"Bearer {token}"})
    assert listing.json()["data"]["pagination"]["total_items"] == 1


def test_api_workflows_approval_test_runs_and_async_jobs(client: TestClient):
    token, _, _ = _register_and_login(client, "qa_eng", "qa@testpilot.ai")
    headers = {"Authorization": f"Bearer {token}"}

    app_id = client.post(
        "/api/v1/applications",
        json={"application_name": "Market App", "application_url": "https://market.example.com", "application_type": "hybrid"},
        headers=headers,
    ).json()["data"]["application_id"]

    proj_id = client.post(
        "/api/v1/projects",
        json={"application_id": app_id, "project_name": "Marketplace Reliability"},
        headers=headers,
    ).json()["data"]["project_id"]

    # Async requirement analysis returns 202 + job_id
    analyze_resp = client.post(
        f"/api/v1/projects/{proj_id}/requirements/analyze",
        json={
            "feature_descriptions": "Clients can hire a freelancer for a single open slot.",
            "expected_behaviour": "Concurrent hire attempts must allow at most one winner.",
        },
        headers=headers,
    )
    assert analyze_resp.status_code == 202
    job_id = analyze_resp.json()["data"]["job_id"]

    job_status = client.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert job_status.status_code == 200
    assert job_status.json()["data"]["status"] == "queued"

    # Persona
    persona_resp = client.post(
        f"/api/v1/projects/{proj_id}/personas",
        json={"persona_name": "Concurrent Client", "user_role": "client"},
        headers=headers,
    )
    assert persona_resp.status_code == 201
    persona_id = persona_resp.json()["data"]["persona_id"]

    # Workflow generated by AI -> starts in pending_review, then approved
    wf_resp = client.post(
        f"/api/v1/projects/{proj_id}/workflows",
        json={
            "workflow_name": "Hire Freelancer",
            "steps": [{"action": "POST", "path": "/api/hire"}],
            "persona_ids": [persona_id],
            "is_ai_generated": True,
        },
        headers=headers,
    )
    assert wf_resp.status_code == 201
    wf_id = wf_resp.json()["data"]["workflow_id"]
    assert wf_resp.json()["data"]["latest_version"]["status"] == "pending_review"

    approve_resp = client.post(
        f"/api/v1/workflows/{wf_id}/approve",
        json={"review_notes": "Verified assertion checks."},
        headers=headers,
    )
    assert approve_resp.status_code == 200
    assert approve_resp.json()["data"]["latest_version"]["status"] == "approved"

    # Test Configuration & Async TestRun with Immutable Snapshot + Cancel
    cfg_resp = client.post(
        f"/api/v1/projects/{proj_id}/test-configurations",
        json={
            "config_name": "50 VU Spike",
            "virtual_users": 50,
            "duration_seconds": 120,
            "test_type": "spike",
            "ramp_up_seconds": 10,
        },
        headers=headers,
    )
    assert cfg_resp.status_code == 201
    cfg_id = cfg_resp.json()["data"]["config_id"]

    run_resp = client.post(
        "/api/v1/test-runs",
        json={"project_id": proj_id, "config_id": cfg_id},
        headers=headers,
    )
    assert run_resp.status_code == 202
    run_data = run_resp.json()["data"]["test_run"]
    run_id = run_data["test_run_id"]
    assert run_data["configuration_snapshot"]["virtual_users"] == 50

    cancel_resp = client.post(f"/api/v1/test-runs/{run_id}/cancel", headers=headers)
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["data"]["status"] == "cancelled"

    results_resp = client.get(f"/api/v1/test-runs/{run_id}/results", headers=headers)
    assert results_resp.status_code == 200

    rep_resp = client.post(f"/api/v1/test-runs/{run_id}/reports", json={"report_type": "pdf"}, headers=headers)
    assert rep_resp.status_code == 202


def test_api_validation_and_error_envelope_consistency(client: TestClient):
    # Unauthenticated request -> standard error envelope
    unauth = client.get("/api/v1/projects")
    assert unauth.status_code == 401
    err = unauth.json()
    assert err["success"] is False
    assert err["error"]["code"] == "MISSING_TOKEN"
    assert "request_id" in err

    # Invalid payload (virtual_users > 500) -> 422
    token, _, _ = _register_and_login(client, "val_dev", "val@testpilot.ai")
    headers = {"Authorization": f"Bearer {token}"}
    app_id = client.post(
        "/api/v1/applications",
        json={"application_name": "App", "application_url": "https://app.example.com", "application_type": "web"},
        headers=headers,
    ).json()["data"]["application_id"]
    proj_id = client.post(
        "/api/v1/projects",
        json={"application_id": app_id, "project_name": "Val Proj"},
        headers=headers,
    ).json()["data"]["project_id"]

    bad_cfg = client.post(
        f"/api/v1/projects/{proj_id}/test-configurations",
        json={"config_name": "Too Large", "virtual_users": 9999, "duration_seconds": 60, "test_type": "load"},
        headers=headers,
    )
    assert bad_cfg.status_code == 422
    assert bad_cfg.json()["success"] is False
    assert bad_cfg.json()["error"]["code"] == "VALIDATION_ERROR"

    # Not found -> 404
    not_found = client.get(f"/api/v1/projects/{uuid.uuid4()}", headers=headers)
    assert not_found.status_code == 404
    assert not_found.json()["error"]["code"] == "PROJECT_NOT_FOUND"


def test_openapi_swagger_and_redoc_enabled(client: TestClient):
    openapi_resp = client.get("/openapi.json")
    assert openapi_resp.status_code == 200
    spec = openapi_resp.json()
    assert spec["info"]["title"] == "TestPilot AI API"
    assert spec["info"]["version"] == "1.0.0"

    assert client.get("/docs").status_code == 200
    assert client.get("/redoc").status_code == 200
