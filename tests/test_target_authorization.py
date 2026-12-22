"""Phase 5.2 tests: TargetAuthorization model, API RBAC, scope/SSRF enforcement, rate/concurrency controls, Redis & PG migration."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import time
from typing import Dict
import uuid
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.core.cache import CacheBackend
from app.core.config import get_settings
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    RateLimitError,
    ServiceUnavailableError,
    SSRFBlockedError,
)
from app.models import Application, Project, TargetAuthorization, User
from app.services.target_authorization_service import TargetAuthorizationService
from tests.integration_fixtures import isolated_redis_namespace

REPO_ROOT = Path(__file__).resolve().parent.parent


def _register_and_login(client, username: str, email: str, password: str = "StrongPass123!") -> tuple[Dict[str, str], uuid.UUID]:
    assert client.post("/api/v1/auth/register", json={"username": username, "email": email, "password": password}).status_code == 201
    r_login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    data = r_login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["user_id"])


def _seed_project_app(db_session, uid: uuid.UUID) -> tuple[Project, Application]:
    suffix = uuid.uuid4().hex[:6]
    app_row = Application(
        application_name=f"SecApp {suffix}",
        application_url="https://staging.example.com",
        application_type="web",
        owner_id=uid,
    )
    db_session.add(app_row)
    db_session.flush()
    proj = Project(
        user_id=uid,
        application_id=app_row.application_id,
        project_name=f"SecProj {suffix}",
        status="active",
    )
    db_session.add(proj)
    db_session.commit()
    db_session.refresh(proj)
    db_session.refresh(app_row)
    return proj, app_row


def _make_memory_cache() -> CacheBackend:
    cache = CacheBackend(redis_url="redis://127.0.0.1:1/0")
    cache._redis_available = False
    cache._redis_retry_after = time.monotonic() + 3600.0
    return cache


def test_target_authorization_api_rbac_validation_and_revocation(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    owner_headers, uid = _register_and_login(client, f"ta_o_{suffix}", f"ta_o_{suffix}@testpilot.ai")
    other_headers, _ = _register_and_login(client, f"ta_x_{suffix}", f"ta_x_{suffix}@testpilot.ai")
    viewer_headers, vid = _register_and_login(client, f"ta_v_{suffix}", f"ta_v_{suffix}@testpilot.ai")
    api_db_session.get(User, vid).role = "viewer"
    api_db_session.commit()

    proj, app_row = _seed_project_app(api_db_session, uid)
    valid_until = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()

    base_payload = {
        "application_id": str(app_row.application_id),
        "environment": "staging",
        "allowed_domains": ["staging.example.com"],
        "allowed_ports": [443],
        "allowed_path_prefixes": ["/api"],
        "max_rps": 3,
        "max_concurrency": 1,
        "valid_until": valid_until,
    }

    # Wildcard domain, invalid port, traversal path rejected
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-authorizations", json={**base_payload, "allowed_domains": ["*.example.com"]}, headers=owner_headers).status_code == 422
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-authorizations", json={**base_payload, "allowed_ports": [70000]}, headers=owner_headers).status_code == 422
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-authorizations", json={**base_payload, "allowed_path_prefixes": ["/api/../secret"]}, headers=owner_headers).status_code == 422

    # Non-admin production authorization rejected (403)
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-authorizations", json={**base_payload, "environment": "production"}, headers=owner_headers).status_code == 403

    # Viewer and unauthenticated rejected
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-authorizations", json=base_payload, headers=viewer_headers).status_code == 403
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-authorizations", json=base_payload).status_code == 401

    # Owner creates valid staging authorization
    created = client.post(f"/api/v1/projects/{proj.project_id}/security-authorizations", json=base_payload, headers=owner_headers)
    assert created.status_code == 201
    auth_id = created.json()["data"]["authorization_id"]

    # Cross-user GET hides existence (404); list rejects (403)
    assert client.get(f"/api/v1/security-authorizations/{auth_id}", headers=other_headers).status_code == 404
    assert client.get(f"/api/v1/projects/{proj.project_id}/security-authorizations", headers=other_headers).status_code == 403
    assert client.get(f"/api/v1/projects/{proj.project_id}/security-authorizations", headers=owner_headers).status_code == 200

    # Revoke (viewer denied, owner succeeds, idempotent repeat)
    assert client.post(f"/api/v1/security-authorizations/{auth_id}/revoke", headers=viewer_headers).status_code == 403
    rev = client.post(f"/api/v1/security-authorizations/{auth_id}/revoke", json={"reason": "Window closed"}, headers=owner_headers)
    assert rev.status_code == 200
    assert rev.json()["data"]["status"] == "revoked"
    assert client.post(f"/api/v1/security-authorizations/{auth_id}/revoke", headers=owner_headers).status_code == 200


def test_enforcement_scope_ssrf_redirects_rate_concurrency_and_expiry(api_db_session):
    suffix = uuid.uuid4().hex[:6]
    u = User(username=f"enf_{suffix}", email=f"enf_{suffix}@testpilot.ai", password_hash="h", role="developer")
    api_db_session.add(u)
    api_db_session.commit()
    proj, app_row = _seed_project_app(api_db_session, u.user_id)
    other_proj, _ = _seed_project_app(api_db_session, u.user_id)

    now = datetime.now(timezone.utc)
    auth = TargetAuthorization(
        project_id=proj.project_id,
        application_id=app_row.application_id,
        approved_by=u.user_id,
        environment="staging",
        allowed_domains=["staging.example.com"],
        allowed_ports=[443],
        allowed_path_prefixes=["/api"],
        max_rps=2,
        max_concurrency=1,
        status="active",
        valid_from=now - timedelta(minutes=5),
        valid_until=now + timedelta(hours=1),
    )
    api_db_session.add(auth)
    api_db_session.commit()
    api_db_session.refresh(auth)

    mem = _make_memory_cache()

    # Valid in-scope request passes
    TargetAuthorizationService.validate_outbound_request(
        api_db_session,
        authorization_id=auth.authorization_id,
        project_id=proj.project_id,
        url="https://staging.example.com/api/v1/items",
        resolve_dns=False,
        enforce_rate_limit=True,
        cache=mem,
        now=now,
    )

    # Wrong project rejected
    with pytest.raises(AuthorizationError) as exc_proj:
        TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=other_proj.project_id, url="https://staging.example.com/api/items", resolve_dns=False, now=now)
    assert exc_proj.value.code == "AUTHORIZATION_PROJECT_MISMATCH"

    # Out-of-scope domain, redirect, port, path rejected
    with pytest.raises(AuthorizationError) as exc_dom:
        TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=proj.project_id, url="https://evil.example.com/api/items", resolve_dns=False, now=now)
    assert exc_dom.value.code == "DOMAIN_OUT_OF_SCOPE"

    with pytest.raises(AuthorizationError) as exc_red:
        TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=proj.project_id, url="https://evil.example.com/api/items", is_redirect=True, resolve_dns=False, now=now)
    assert exc_red.value.code == "REDIRECT_OUT_OF_SCOPE"

    with pytest.raises(AuthorizationError) as exc_port:
        TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=proj.project_id, url="https://staging.example.com:8443/api/items", resolve_dns=False, now=now)
    assert exc_port.value.code == "PORT_OUT_OF_SCOPE"

    with pytest.raises(AuthorizationError) as exc_path:
        TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=proj.project_id, url="https://staging.example.com/admin/debug", resolve_dns=False, now=now)
    assert exc_path.value.code == "PATH_OUT_OF_SCOPE"

    # SSRF loopback/private IP rejected
    with pytest.raises(SSRFBlockedError):
        TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=proj.project_id, url="http://127.0.0.1/api/items", resolve_dns=False, now=now)

    # Rate limit enforcement (max_rps=2; 1 already consumed above)
    TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=proj.project_id, url="https://staging.example.com/api/2", resolve_dns=False, enforce_rate_limit=True, cache=mem, now=now)
    with pytest.raises(RateLimitError):
        TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=proj.project_id, url="https://staging.example.com/api/3", resolve_dns=False, enforce_rate_limit=True, cache=mem, now=now)

    # Fail-closed when distributed controls required and Redis unavailable
    with pytest.raises(ServiceUnavailableError):
        TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=proj.project_id, url="https://staging.example.com/api/4", resolve_dns=False, enforce_rate_limit=True, require_distributed_controls=True, cache=mem, now=now)

    # Concurrency slot enforcement (max_concurrency=1)
    slot = TargetAuthorizationService.acquire_concurrency_slot(auth, worker_id="w1", cache=mem)
    with pytest.raises(ConflictError):
        TargetAuthorizationService.acquire_concurrency_slot(auth, worker_id="w2", cache=mem)
    assert TargetAuthorizationService.release_concurrency_slot(slot, cache=mem) is True

    # Expiry check marks authorization expired
    with pytest.raises(AuthorizationError) as exc_exp:
        TargetAuthorizationService.validate_outbound_request(api_db_session, authorization_id=auth.authorization_id, project_id=proj.project_id, url="https://staging.example.com/api/items", resolve_dns=False, now=now + timedelta(hours=2))
    assert exc_exp.value.code == "AUTHORIZATION_EXPIRED"
    api_db_session.refresh(auth)
    assert auth.status == "expired"


@pytest.mark.integration
def test_real_redis_target_authorization_concurrency_slots():
    with isolated_redis_namespace() as (cache_a, _store, prefix):
        cache_b = CacheBackend(redis_url=cache_a._redis_url)
        fake_auth = TargetAuthorization(
            authorization_id=uuid.uuid4(),
            max_concurrency=1,
        )
        slot = TargetAuthorizationService.acquire_concurrency_slot(
            fake_auth,
            worker_id=f"{prefix}-w1",
            ttl_seconds=30,
            require_distributed_controls=True,
            cache=cache_a,
        )
        try:
            with pytest.raises(ConflictError):
                TargetAuthorizationService.acquire_concurrency_slot(
                    fake_auth,
                    worker_id=f"{prefix}-w2",
                    ttl_seconds=30,
                    require_distributed_controls=True,
                    cache=cache_b,
                )
        finally:
            assert TargetAuthorizationService.release_concurrency_slot(slot, cache=cache_a) is True


def test_pg_migration_0008_upgrade_and_downgrade():
    base_url = os.getenv("TEST_DATABASE_URL") or get_settings().database_url
    if not base_url.startswith("postgresql"):
        pytest.skip("Live PostgreSQL is unavailable; migration 0008 PG verification skipped.")
    try:
        probe = create_engine(base_url, connect_args={"connect_timeout": 2})
        with probe.connect() as conn:
            conn.execute(text("SELECT 1"))
        probe.dispose()
    except Exception:
        pytest.skip("Live PostgreSQL is unavailable; migration 0008 PG verification skipped.")

    db_name = f"testpilot_m0008_{uuid.uuid4().hex[:8]}"
    admin_url = base_url.rsplit("/", 1)[0] + "/postgres"
    test_url = base_url.rsplit("/", 1)[0] + f"/{db_name}"
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option("sqlalchemy.url", test_url)

        prev = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = test_url
        try:
            get_settings.cache_clear()
            command.upgrade(cfg, "0008_target_authorizations")
            eng = create_engine(test_url)
            try:
                assert "target_authorizations" in inspect(eng).get_table_names()
            finally:
                eng.dispose()

            command.downgrade(cfg, "0007_report_export_lifecycle")
            eng2 = create_engine(test_url)
            try:
                assert "target_authorizations" not in inspect(eng2).get_table_names()
            finally:
                eng2.dispose()
            command.upgrade(cfg, "head")
        finally:
            if prev is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev
            get_settings.cache_clear()
    finally:
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    f"WHERE datname = '{db_name}' AND pid <> pg_backend_pid()"
                )
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
        admin_engine.dispose()
