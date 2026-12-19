"""Phase 4.4 tests: Execution lifecycle recovery, reconciliation, lock ownership, and cancel API wiring."""

from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
import uuid
from unittest.mock import MagicMock
from app.api.deps import get_execution_orchestration_service
from app.core.cache import CacheBackend, JobStore, job_store as global_job_store
from app.models import (
    Application,
    Project,
    TestConfiguration,
    TestResult,
    TestRun,
    User,
)
from app.services.execution_reconciliation_service import ExecutionReconciliationService

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False


def _seed_test_run(
    db_session,
    *,
    status: str = "running",
    started_at: Optional[datetime] = None,
    completed_at: Optional[datetime] = None,
    with_result: bool = False,
) -> tuple[User, TestRun]:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"p44_tester_{suffix}",
        email=f"p44_{suffix}@example.com",
        password_hash="hashed-password",
        role="developer",
    )
    db_session.add(user)
    db_session.flush()

    target_app = Application(
        application_name=f"App {suffix}",
        application_url="https://example.com",
        application_type="web",
        owner_id=user.user_id,
    )
    db_session.add(target_app)
    db_session.flush()

    project = Project(
        user_id=user.user_id,
        application_id=target_app.application_id,
        project_name=f"Project {suffix}",
        status="active",
    )
    db_session.add(project)
    db_session.flush()

    cfg = TestConfiguration(
        project_id=project.project_id,
        config_name=f"Cfg {suffix}",
        virtual_users=5,
        duration_seconds=30,
        test_type="load",
        ramp_up_seconds=5,
    )
    db_session.add(cfg)
    db_session.flush()

    run = TestRun(
        project_id=project.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={
            "virtual_users": 5,
            "test_duration_seconds": 30,
            "ramp_up_seconds": 5,
        },
        status=status,
        started_at=started_at,
        completed_at=completed_at,
    )
    db_session.add(run)
    db_session.flush()

    if with_result:
        db_session.add(
            TestResult(
                test_run_id=run.test_run_id,
                test_name="step_1_home",
                status="passed",
                error_message=None,
            )
        )
    db_session.commit()
    db_session.refresh(run)
    return user, run


def _make_isolated_store() -> tuple[CacheBackend, JobStore]:
    cache = CacheBackend(redis_url="redis://127.0.0.1:1/0")
    cache._redis_available = False  # Deterministic in-memory store for unit tests
    return cache, JobStore(cache)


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


def test_status_mismatches_and_dry_run_reconciliation(api_db_session):
    db_session = api_db_session
    cache, store = _make_isolated_store()
    now = datetime.now(timezone.utc)
    _, run_ambiguous = _seed_test_run(db_session, status="queued")
    _, run_job_failed = _seed_test_run(db_session, status="running", started_at=now - timedelta(minutes=2))

    # 1) Job running while TestRun is queued -> manual_investigation (do not auto-mutate)
    job_id_1 = str(uuid.uuid4())
    store.save_job(job_id_1, {"job_id": job_id_1, "job_type": "test_run", "status": "running", "resource_id": str(run_ambiguous.test_run_id)})
    store.set_active_job("test_run", str(run_ambiguous.test_run_id), job_id_1)

    # 2) Job failed while TestRun is running without lock -> safe repair
    job_id_2 = str(uuid.uuid4())
    store.save_job(job_id_2, {"job_id": job_id_2, "job_type": "test_run", "status": "failed", "resource_id": str(run_job_failed.test_run_id)})
    store.set_active_job("test_run", str(run_job_failed.test_run_id), job_id_2)

    svc = ExecutionReconciliationService(cache_backend=cache, job_store=store)

    res_amb = svc.reconcile_test_run(db_session, run_ambiguous.test_run_id, now=now)
    assert res_amb.action == "manual_investigation"
    assert res_amb.issues[0].kind == "job_running_run_queued"
    db_session.refresh(run_ambiguous)
    assert run_ambiguous.status == "queued"

    # Dry-run must not mutate DB or active job pointer
    res_dry = svc.reconcile_test_run(db_session, run_job_failed.test_run_id, dry_run=True, now=now)
    assert res_dry.action == "would_repair"
    db_session.refresh(run_job_failed)
    assert run_job_failed.status == "running"
    assert store.get_active_job("test_run", str(run_job_failed.test_run_id)) == job_id_2

    # Live repair transitions TestRun to failed and clears active job ref
    res_live = svc.reconcile_test_run(db_session, run_job_failed.test_run_id, now=now)
    assert res_live.action == "repaired"
    assert "marked_run_failed_from_job" in res_live.repairs_applied
    db_session.refresh(run_job_failed)
    assert run_job_failed.status == "failed"
    assert store.get_active_job("test_run", str(run_job_failed.test_run_id)) is None


def test_abandoned_running_job_active_lock_protection_and_idempotency(api_db_session):
    db_session = api_db_session
    cache, store = _make_isolated_store()
    now = datetime.now(timezone.utc)
    _, run_slow = _seed_test_run(db_session, status="running", started_at=now - timedelta(seconds=30))
    _, run_locked = _seed_test_run(db_session, status="running", started_at=now - timedelta(hours=1))
    _, run_abandoned = _seed_test_run(
        db_session,
        status="running",
        started_at=now - timedelta(hours=1),
        with_result=True,
    )

    lock_key = f"lock:test_run_exec:{run_locked.test_run_id}"
    owner_token = cache.acquire_lock(lock_key, ttl_seconds=300)
    assert owner_token is not None

    job_abandoned = str(uuid.uuid4())
    store.save_job(job_abandoned, {"job_id": job_abandoned, "job_type": "test_run", "status": "running", "resource_id": str(run_abandoned.test_run_id)})
    store.set_active_job("test_run", str(run_abandoned.test_run_id), job_abandoned)

    svc = ExecutionReconciliationService(
        cache_backend=cache,
        job_store=store,
        abandoned_run_grace_seconds=300.0,
    )

    # Slow execution within grace threshold is skipped
    assert svc.reconcile_test_run(db_session, run_slow.test_run_id, now=now).action == "skipped"
    # Active lock protects running job even past grace threshold
    assert svc.reconcile_test_run(db_session, run_locked.test_run_id, now=now).action == "skipped"
    assert cache.get_lock_owner(lock_key) == owner_token

    # Abandoned run with no lock past threshold is marked failed while preserving persisted results
    repaired = svc.reconcile_test_run(db_session, run_abandoned.test_run_id, now=now)
    assert repaired.action == "repaired"
    assert repaired.preserved_results_count == 1
    assert repaired.run_status_after == "failed"
    assert store.get_job(job_abandoned)["result"]["error_category"] == "worker_crash_abandoned"
    assert store.get_active_job("test_run", str(run_abandoned.test_run_id)) is None

    # Duplicate recovery pass is a clean no-op
    second = svc.reconcile_test_run(db_session, run_abandoned.test_run_id, now=now)
    assert second.action == "skipped"
    assert second.issues == []


def test_celery_crash_redaction_and_unsubmitted_queued_job(api_db_session):
    db_session = api_db_session
    cache, store = _make_isolated_store()
    now = datetime.now(timezone.utc)
    _, run_crashed = _seed_test_run(db_session, status="running", started_at=now - timedelta(minutes=5))
    _, run_unsubmitted = _seed_test_run(db_session, status="queued")

    job_crashed = str(uuid.uuid4())
    store.save_job(job_crashed, {"job_id": job_crashed, "job_type": "test_run", "status": "running", "resource_id": str(run_crashed.test_run_id)})
    store.set_active_job("test_run", str(run_crashed.test_run_id), job_crashed)

    job_unsubmitted = str(uuid.uuid4())
    store.save_job(
        job_unsubmitted,
        {
            "job_id": job_unsubmitted,
            "job_type": "test_run",
            "status": "queued",
            "resource_id": str(run_unsubmitted.test_run_id),
            "updated_at": (now - timedelta(minutes=10)).isoformat(),
        },
    )
    store.set_active_job("test_run", str(run_unsubmitted.test_run_id), job_unsubmitted)

    def _fake_celery_lookup(jid: str) -> Optional[Dict[str, object]]:
        if jid == job_crashed:
            return {"state": "FAILURE", "error": "Crash with Bearer secret-token-xyz123 and password=supersecret"}
        if jid == job_unsubmitted:
            return {"state": "NOT_SUBMITTED", "submitted": False}
        return None

    svc = ExecutionReconciliationService(
        cache_backend=cache,
        job_store=store,
        celery_status_lookup=_fake_celery_lookup,
        queued_submission_grace_seconds=60.0,
    )

    res_crash = svc.reconcile_test_run(db_session, run_crashed.test_run_id, now=now)
    assert res_crash.action == "repaired"
    stored_crash = store.get_job(job_crashed)
    assert stored_crash["status"] == "failed"
    assert stored_crash["result"]["error_category"] == "celery_worker_failure"
    assert "secret-token-xyz123" not in (stored_crash.get("error") or "")
    assert "supersecret" not in (stored_crash.get("error") or "")

    res_unsub = svc.reconcile_test_run(db_session, run_unsubmitted.test_run_id, now=now)
    assert res_unsub.action == "repaired"
    assert store.get_job(job_unsubmitted)["result"]["error_category"] == "dispatch_missing"
    db_session.refresh(run_unsubmitted)
    assert run_unsubmitted.status == "failed"


def test_completed_cancelled_preservation_stale_lock_and_lock_ownership(api_db_session):
    db_session = api_db_session
    cache, store = _make_isolated_store()
    now = datetime.now(timezone.utc)
    _, run_done = _seed_test_run(
        db_session,
        status="completed",
        started_at=now - timedelta(minutes=5),
        completed_at=now - timedelta(minutes=4),
        with_result=True,
    )
    _, run_cancelled = _seed_test_run(
        db_session,
        status="cancelled",
        started_at=now - timedelta(minutes=5),
        completed_at=now - timedelta(minutes=4),
    )

    # Completed run with stale JobStore status + leftover lock
    job_done = str(uuid.uuid4())
    store.save_job(job_done, {"job_id": job_done, "job_type": "test_run", "status": "running", "resource_id": str(run_done.test_run_id)})
    store.set_active_job("test_run", str(run_done.test_run_id), job_done)
    stale_lock_key = f"lock:test_run_exec:{run_done.test_run_id}"
    stale_tok = cache.acquire_lock(stale_lock_key, ttl_seconds=60)
    assert stale_tok is not None

    # Cancelled run with stale active JobStore entry
    job_cancel = str(uuid.uuid4())
    store.save_job(job_cancel, {"job_id": job_cancel, "job_type": "test_run", "status": "running", "resource_id": str(run_cancelled.test_run_id)})
    store.set_active_job("test_run", str(run_cancelled.test_run_id), job_cancel)

    svc = ExecutionReconciliationService(cache_backend=cache, job_store=store)

    res_done = svc.reconcile_test_run(db_session, run_done.test_run_id, now=now)
    assert res_done.action == "repaired"
    assert "released_stale_lock" in res_done.repairs_applied
    assert "synced_job_completed" in res_done.repairs_applied
    assert res_done.preserved_results_count == 1
    assert cache.get_lock_owner(stale_lock_key) is None
    assert store.get_job(job_done)["status"] == "completed"
    db_session.refresh(run_done)
    assert run_done.status == "completed"

    res_cancel = svc.reconcile_test_run(db_session, run_cancelled.test_run_id, now=now)
    assert res_cancel.action == "repaired"
    assert store.get_job(job_cancel)["status"] == "cancelled"
    assert store.get_active_job("test_run", str(run_cancelled.test_run_id)) is None
    db_session.refresh(run_cancelled)
    assert run_cancelled.status == "cancelled"

    # Stale worker token cannot release or renew a newer worker's lock
    key = "lock:test_run_exec:ownership-test"
    tok_new = cache.acquire_lock(key, ttl_seconds=60)
    assert tok_new is not None
    tok_stale = f"{tok_new}-stale"
    assert cache.release_lock(key, tok_stale) is False
    assert cache.renew_lock(key, tok_stale, ttl_seconds=120) is False
    assert cache.get_lock_owner(key) == tok_new
    assert cache.renew_lock(key, tok_new, ttl_seconds=120) is True
    assert cache.release_lock(key, tok_new) is True
    assert cache.get_lock_owner(key) is None


def test_batch_failure_isolation(api_db_session):
    db_session = api_db_session
    cache, store = _make_isolated_store()
    now = datetime.now(timezone.utc)
    _, run_ok = _seed_test_run(db_session, status="cancelled")
    _, run_boom = _seed_test_run(db_session, status="running", started_at=now - timedelta(hours=1))

    job_ok = str(uuid.uuid4())
    store.save_job(job_ok, {"job_id": job_ok, "job_type": "test_run", "status": "running", "resource_id": str(run_ok.test_run_id)})
    store.set_active_job("test_run", str(run_ok.test_run_id), job_ok)

    svc = ExecutionReconciliationService(cache_backend=cache, job_store=store, abandoned_run_grace_seconds=60.0)
    original_reconcile = svc.reconcile_test_run

    def _flaky_reconcile(db, test_run_id, **kwargs):
        if test_run_id == run_boom.test_run_id:
            raise RuntimeError("boom with password=hidden")
        return original_reconcile(db, test_run_id, **kwargs)

    svc.reconcile_test_run = _flaky_reconcile  # type: ignore[method-assign]
    summary = svc.reconcile_batch(db_session, test_run_ids=[run_boom.test_run_id, run_ok.test_run_id], now=now)
    assert summary.inspected == 2
    assert summary.failed == 1
    assert summary.repaired == 1
    failed_item = next(i for i in summary.items if i.test_run_id == run_boom.test_run_id)
    assert "hidden" not in (failed_item.error_message or "")


def test_cancel_api_wires_through_orchestration_service(client, api_db_session):
    db_session = api_db_session
    suffix = uuid.uuid4().hex[:6]
    auth_headers = _register_and_login(client, f"cancel_{suffix}", f"cancel_{suffix}@testpilot.ai")
    # Create app, project, config via existing API helpers or directly
    app_resp = client.post(
        "/api/v1/applications",
        json={
            "application_name": f"CancelTestApp-{uuid.uuid4().hex[:6]}",
            "application_url": "https://example.com",
            "application_type": "web",
        },
        headers=auth_headers,
    )
    assert app_resp.status_code == 201
    app_id = app_resp.json()["data"]["application_id"]

    proj_resp = client.post(
        "/api/v1/projects",
        json={"project_name": "Cancel Proj", "application_id": app_id},
        headers=auth_headers,
    )
    assert proj_resp.status_code == 201
    project_id = proj_resp.json()["data"]["project_id"]

    cfg_resp = client.post(
        f"/api/v1/projects/{project_id}/test-configurations",
        json={
            "config_name": "Cancel Cfg",
            "virtual_users": 5,
            "duration_seconds": 30,
            "test_type": "load",
            "ramp_up_seconds": 5,
        },
        headers=auth_headers,
    )
    assert cfg_resp.status_code == 201
    config_id = cfg_resp.json()["data"]["config_id"]

    run_resp = client.post(
        "/api/v1/test-runs",
        json={"project_id": project_id, "config_id": config_id},
        headers=auth_headers,
    )
    assert run_resp.status_code == 202
    run_id = uuid.UUID(run_resp.json()["data"]["test_run"]["test_run_id"])
    job_id = run_resp.json()["data"]["job"]["job_id"]

    # Simulate running state
    run_obj = db_session.get(TestRun, run_id)
    run_obj.status = "running"
    run_obj.started_at = datetime.now(timezone.utc)
    db_session.commit()
    global_job_store.save_job(job_id, {"job_id": job_id, "job_type": "test_run", "status": "running", "resource_id": str(run_id)})
    global_job_store.set_active_job("test_run", str(run_id), job_id)

    mock_orch = MagicMock()

    def _fake_cancel(db, *, test_run_id, current_user=None, **_kwargs):
        r = db.get(TestRun, test_run_id)
        r.status = "cancelled"
        r.completed_at = datetime.now(timezone.utc)
        db.commit()
        return MagicMock(test_run_id=test_run_id, run_status="cancelled")

    mock_orch.cancel_test_run.side_effect = _fake_cancel
    client.app.dependency_overrides[get_execution_orchestration_service] = lambda: mock_orch
    try:
        cancel_resp = client.post(f"/api/v1/test-runs/{run_id}/cancel", headers=auth_headers)
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["data"]["status"] == "cancelled"
        assert mock_orch.cancel_test_run.call_count == 1
        assert global_job_store.get_job(job_id)["status"] == "cancelled"
        assert global_job_store.get_active_job("test_run", str(run_id)) is None

        # Repeated cancellation remains idempotent
        repeat_resp = client.post(f"/api/v1/test-runs/{run_id}/cancel", headers=auth_headers)
        assert repeat_resp.status_code == 200
        assert repeat_resp.json()["data"]["status"] == "cancelled"
    finally:
        client.app.dependency_overrides.pop(get_execution_orchestration_service, None)
