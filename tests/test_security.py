"""Security tests: JWT, RBAC, Cross-User isolation, SSRF, Payload limits, Rate Limiting."""

import socket
import uuid
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from app.core.config import get_settings
from app.models import User


def _register_and_login(client: TestClient, username: str, email: str, password: str = "StrongPass123!"):
    client.post("/api/v1/auth/register", json={"username": username, "email": email, "password": password})
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    return r.json()["data"]


def test_security_invalid_expired_and_revoked_jwt(client: TestClient):
    # Invalid JWT
    r = client.get("/api/v1/projects", headers={"Authorization": "Bearer not.a.real.jwt"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "INVALID_TOKEN"

    # Logout revokes access & refresh tokens
    auth = _register_and_login(client, "sec_user", "sec@testpilot.ai")
    access = auth["access_token"]
    refresh = auth["refresh_token"]

    out = client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": refresh},
        headers={"Authorization": f"Bearer {access}"},
    )
    assert out.status_code == 200

    # Access token is rejected after logout
    after_logout = client.get("/api/v1/projects", headers={"Authorization": f"Bearer {access}"})
    assert after_logout.status_code == 401
    assert after_logout.json()["error"]["code"] == "TOKEN_REVOKED"

    # Refresh token is also rejected
    after_refresh = client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
    assert after_refresh.status_code == 401


def test_security_cross_user_project_isolation_and_viewer_rbac(client: TestClient, api_db_session: Session):
    user_a = _register_and_login(client, "alice", "alice@testpilot.ai")
    user_b = _register_and_login(client, "bob", "bob@testpilot.ai")

    headers_a = {"Authorization": f"Bearer {user_a['access_token']}"}
    headers_b = {"Authorization": f"Bearer {user_b['access_token']}"}

    # Alice registers app and creates project
    app_id = client.post(
        "/api/v1/applications",
        json={"application_name": "Alice App", "application_url": "https://alice.example.com", "application_type": "web"},
        headers=headers_a,
    ).json()["data"]["application_id"]
    proj_id = client.post(
        "/api/v1/projects",
        json={"application_id": app_id, "project_name": "Alice Secret Project"},
        headers=headers_a,
    ).json()["data"]["project_id"]

    # Bob cannot read or modify Alice's project
    assert client.get(f"/api/v1/projects/{proj_id}", headers=headers_b).status_code == 403
    assert client.patch(f"/api/v1/projects/{proj_id}", json={"project_name": "Hacked"}, headers=headers_b).status_code == 403

    # Developer cannot hit admin AI health endpoint
    assert client.get("/api/v1/admin/ai/health", headers=headers_a).status_code == 403

    # Promote Bob to Viewer directly in DB and verify Viewer cannot create resources
    bob_db = api_db_session.get(User, uuid.UUID(user_b["user"]["user_id"]))
    assert bob_db is not None
    bob_db.role = "viewer"
    api_db_session.commit()

    viewer_token = _register_and_login(client, "bob", "bob@testpilot.ai") if False else client.post(
        "/api/v1/auth/login", json={"email": "bob@testpilot.ai", "password": "StrongPass123!"}
    ).json()["data"]["access_token"]
    viewer_write = client.post(
        "/api/v1/applications",
        json={"application_name": "Viewer App", "application_url": "https://viewer.example.com", "application_type": "web"},
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert viewer_write.status_code == 403


def test_security_ssrf_and_dns_rebinding_protection(client: TestClient, monkeypatch):
    auth = _register_and_login(client, "ssrf_tester", "ssrf@testpilot.ai")
    headers = {"Authorization": f"Bearer {auth['access_token']}"}

    disallowed_urls = [
        "http://localhost:8000",
        "http://127.0.0.1/admin",
        "http://10.0.0.5/internal",
        "http://172.16.0.10",
        "http://192.168.1.1",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]:8080",
        "http://[fc00::1]/secret",
        "file:///etc/passwd",
        "ftp://example.com/data",
    ]
    for url in disallowed_urls:
        r = client.post(
            "/api/v1/applications",
            json={"application_name": "Bad Target", "application_url": url, "application_type": "web"},
            headers=headers,
        )
        assert r.status_code in (400, 422), f"SSRF URL should have been blocked: {url}"

    # Simulate DNS rebinding resolving a hostname to private IP 10.1.2.3
    def _fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", port))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    rebinding_resp = client.post(
        "/api/v1/applications",
        json={"application_name": "Rebind App", "application_url": "https://rebind.attacker.example", "application_type": "web"},
        headers=headers,
    )
    assert rebinding_resp.status_code in (400, 422)


def test_security_oversized_payload_and_rate_limiting(client: TestClient, monkeypatch):
    # Oversized payload check -> 413
    monkeypatch.setenv("MAX_REQUEST_SIZE_BYTES", "256")
    get_settings.cache_clear()

    big_payload = {"username": "biguser", "email": "big@testpilot.ai", "password": "A" * 500}
    r_big = client.post("/api/v1/auth/register", json=big_payload)
    assert r_big.status_code == 413
    assert r_big.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    # Restore normal request size limit and test rate limiting -> 429
    monkeypatch.setenv("MAX_REQUEST_SIZE_BYTES", "2097152")
    monkeypatch.setenv("RATE_LIMIT_REQUESTS", "3")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")
    get_settings.cache_clear()

    for _ in range(3):
        ok = client.get("/api/v1/health")
        assert ok.status_code == 200

    limited = client.get("/api/v1/health")
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
    assert "Retry-After" in limited.headers
