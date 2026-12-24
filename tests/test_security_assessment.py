"""Phase 5.3 tests: SecurityAssessment lifecycle, scope snapshot, atomic claims, cancellation, RBAC, and migration 0009."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from typing import Dict
import uuid
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.core.cache import get_cache_backend, job_store
from app.core.config import get_settings
from app.core.exceptions import ConflictError
from app.models import (
    Application,
    Project,
    SecurityAssessment,
    TargetAuthorization,
    TestRun,
    User,
)
from app.services.security_assessment_service import SecurityAssessmentService
from app.workers.tasks import execute_security_assessment_task

TestRun.__test__ = False
REPO_ROOT = Path(__file__).resolve().parent.parent


def _register_and_login(client, username: str, email: str, password: str = "StrongPass123!") -> tuple[Dict[str, str], uuid.UUID]:
    assert client.post("/api/v1/auth/register", json={"username": username, "email": email, "password": password}).status_code == 201
    r_login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    data = r_login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["user_id"])


def _seed_authorized_project(db_session, uid: uuid.UUID, *, status: str = "active", expired: bool = False) -> tuple[Project, TargetAuthorization]:
    suffix = uuid.uuid4().hex[:6]
    app_row = Application(application_name=f"SAApp {suffix}", application_url="https://staging.example.com", application_type="web", owner_id=uid)
    db_session.add(app_row)
    db_session.flush()
    proj = Project(user_id=uid, application_id=app_row.application_id, project_name=f"SAProj {suffix}", status="active")
    db_session.add(proj)
    db_session.flush()
    now = datetime.now(timezone.utc)
    auth = TargetAuthorization(
        project_id=proj.project_id,
        application_id=app_row.application_id,
        approved_by=uid,
        environment="staging",
        allowed_domains=["staging.example.com"],
        allowed_ports=[443],
        allowed_path_prefixes=["/api"],
        max_rps=5,
        max_concurrency=2,
        status=status,
        valid_from=now - timedelta(hours=2),
        valid_until=(now - timedelta(minutes=5)) if expired else (now + timedelta(days=2)),
    )
    db_session.add(auth)
    db_session.commit()
    db_session.refresh(proj)
    db_session.refresh(auth)
    return proj, auth


def test_assessment_api_create_scope_limits_idempotency_and_rbac(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    owner_h, uid = _register_and_login(client, f"sa_o_{suffix}", f"sa_o_{suffix}@testpilot.ai")
    other_h, _ = _register_and_login(client, f"sa_x_{suffix}", f"sa_x_{suffix}@testpilot.ai")
    viewer_h, vid = _register_and_login(client, f"sa_v_{suffix}", f"sa_v_{suffix}@testpilot.ai")
    api_db_session.get(User, vid).role = "viewer"
    api_db_session.commit()

    proj, auth = _seed_authorized_project(api_db_session, uid)
    _, auth_revoked = _seed_authorized_project(api_db_session, uid, status="revoked")
    _, auth_expired = _seed_authorized_project(api_db_session, uid, expired=True)

    # Revoked, expired, and scope-expanding requests rejected
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth_revoked.authorization_id)}, headers=owner_h).status_code == 403
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth_expired.authorization_id)}, headers=owner_h).status_code == 403
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth.authorization_id), "max_rps": 50}, headers=owner_h).status_code == 422
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth.authorization_id), "target_domains": ["evil.example.com"]}, headers=owner_h).status_code == 422
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth.authorization_id), "target_path_prefixes": ["/admin"]}, headers=owner_h).status_code == 422

    # Viewer and unauthenticated rejected
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth.authorization_id)}, headers=viewer_h).status_code == 403
    assert client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth.authorization_id)}).status_code == 401

    # Valid creation + Idempotency-Key replay
    idem = f"idem-sa-{suffix}"
    payload = {
        "authorization_id": str(auth.authorization_id),
        "enabled_categories": ["misconfiguration", "api_security"],
        "max_rps": 3,
        "max_concurrency": 1,
        "target_path_prefixes": ["/api/v1"],
    }
    r1 = client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json=payload, headers={**owner_h, "Idempotency-Key": idem})
    assert r1.status_code == 202
    a_id = r1.json()["data"]["assessment"]["assessment_id"]
    run_id = r1.json()["data"]["assessment"]["test_run_id"]
    r2 = client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json=payload, headers={**owner_h, "Idempotency-Key": idem})
    assert r2.status_code == 202
    assert r2.json()["data"]["assessment"]["assessment_id"] == a_id

    # Cross-user existence hidden (404), list denied (403)
    assert client.get(f"/api/v1/security-assessments/{a_id}", headers=other_h).status_code == 404
    assert client.get(f"/api/v1/security-assessments/{a_id}/status", headers=other_h).status_code == 404
    assert client.get(f"/api/v1/projects/{proj.project_id}/security-assessments", headers=other_h).status_code == 403
    assert client.get(f"/api/v1/projects/{proj.project_id}/security-assessments", headers=owner_h).status_code == 200

    # Frozen scope snapshot cannot exceed authorization
    snap = r1.json()["data"]["assessment"]["scope_snapshot"]
    assert snap["max_rps"] == 3
    assert snap["allowed_path_prefixes"] == ["/api/v1"]
    assert api_db_session.get(TestRun, uuid.UUID(run_id)) is not None


def test_assessment_atomic_claim_cancellation_and_revocation_during_exec(client, api_db_session):
    suffix = uuid.uuid4().hex[:6]
    owner_h, uid = _register_and_login(client, f"sal_{suffix}", f"sal_{suffix}@testpilot.ai")
    proj, auth = _seed_authorized_project(api_db_session, uid)

    cache = get_cache_backend()
    cache.reset_memory()
    cache._redis_available = False

    # 1. Complete lifecycle via Celery task + redelivery skip
    r1 = client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth.authorization_id)}, headers=owner_h)
    a1_id = r1.json()["data"]["assessment"]["assessment_id"]
    j1_id = r1.json()["data"]["job"]["job_id"]
    out1 = execute_security_assessment_task.run(job_id=j1_id, assessment_id=a1_id, session_override=api_db_session)
    assert out1["status"] == "completed"
    assert job_store.get_job(j1_id)["status"] == "completed"
    dup = execute_security_assessment_task.run(job_id=j1_id, assessment_id=a1_id, session_override=api_db_session)
    assert dup["skipped_reason"] == "already_terminal"
    # Cannot cancel completed assessment (409)
    assert client.post(f"/api/v1/security-assessments/{a1_id}/cancel", headers=owner_h).status_code == 409

    # 2. Queued cancellation prevents execution
    r2 = client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth.authorization_id)}, headers=owner_h)
    a2_id = r2.json()["data"]["assessment"]["assessment_id"]
    j2_id = r2.json()["data"]["job"]["job_id"]
    c1 = client.post(f"/api/v1/security-assessments/{a2_id}/cancel", headers=owner_h)
    assert c1.status_code == 200 and c1.json()["data"]["status"] == "cancelled"
    # Idempotent repeat cancel
    assert client.post(f"/api/v1/security-assessments/{a2_id}/cancel", headers=owner_h).status_code == 200
    skipped = execute_security_assessment_task.run(job_id=j2_id, assessment_id=a2_id, session_override=api_db_session)
    assert skipped["status"] == "cancelled"
    assert skipped["skipped_reason"] == "already_terminal"

    # 3. Authorization revoked AFTER queueing fails execution cleanly
    r3 = client.post(f"/api/v1/projects/{proj.project_id}/security-assessments", json={"authorization_id": str(auth.authorization_id)}, headers=owner_h)
    a3_id = r3.json()["data"]["assessment"]["assessment_id"]
    j3_id = r3.json()["data"]["job"]["job_id"]
    assert client.post(f"/api/v1/security-authorizations/{auth.authorization_id}/revoke", headers=owner_h).status_code == 200
    rev_out = execute_security_assessment_task.run(job_id=j3_id, assessment_id=a3_id, session_override=api_db_session)
    assert rev_out["status"] == "failed"
    assert rev_out["error_category"] == "authorization_revoked"
    # Historical assessment record remains preserved even though auth is revoked
    persisted = api_db_session.get(SecurityAssessment, uuid.UUID(a3_id))
    assert persisted is not None and persisted.status == "failed"

    # 4. Atomic claim rejects second claimant
    assert SecurityAssessmentService.claim_for_execution(api_db_session, uuid.UUID(a1_id)) is None


def test_pg_migration_0009_upgrade_and_downgrade():
    base_url = os.getenv("TEST_DATABASE_URL") or get_settings().database_url
    if not base_url.startswith("postgresql"):
        pytest.skip("Live PostgreSQL is unavailable; migration 0009 PG verification skipped.")
    try:
        probe = create_engine(base_url, connect_args={"connect_timeout": 2})
        with probe.connect() as conn:
            conn.execute(text("SELECT 1"))
        probe.dispose()
    except Exception:
        pytest.skip("Live PostgreSQL is unavailable; migration 0009 PG verification skipped.")

    db_name = f"testpilot_m0009_{uuid.uuid4().hex[:8]}"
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
            command.upgrade(cfg, "0009_security_assessments")
            eng = create_engine(test_url)
            try:
                assert "security_assessments" in inspect(eng).get_table_names()
                uniques = {u["name"] for u in inspect(eng).get_unique_constraints("security_assessments")}
                assert "uq_security_assessments_test_run_id" in uniques
            finally:
                eng.dispose()

            command.downgrade(cfg, "0008_target_authorizations")
            eng2 = create_engine(test_url)
            try:
                assert "security_assessments" not in inspect(eng2).get_table_names()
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
