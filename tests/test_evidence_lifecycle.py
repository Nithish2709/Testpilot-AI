"""Focused Phase 3.9 tests: evidence deletion consistency, retention policy, reconciliation, and Celery cleanup."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Optional
import uuid
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import get_evidence_store
from app.core.cache import get_cache_backend
from app.core.exceptions import (
    AppError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.execution import EvidenceRef, EvidenceType, LocalEvidenceStore
from app.models import (
    Application,
    Evidence,
    Project,
    TestConfiguration,
    TestRun,
    User,
)
from app.repositories.domain import EvidenceRepository
from app.services.evidence_service import EvidenceService
from app.workers.tasks import cleanup_evidence_task

TestConfiguration.__test__ = False
TestRun.__test__ = False


def _register_and_login(
    client: TestClient,
    username: str,
    email: str,
    password: str = "StrongPass123!",
):
    reg = client.post(
        "/api/v1/auth/register",
        json={"username": username, "email": email, "password": password},
    )
    assert reg.status_code == 201
    login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    data = login.json()["data"]
    return data["access_token"], uuid.UUID(data["user"]["user_id"])


def _seed_run(
    db: Session,
    *,
    user_id: Optional[uuid.UUID] = None,
    status: str = "completed",
    role: str = "developer",
    tag: Optional[str] = None,
):
    suffix = tag or uuid.uuid4().hex[:8]
    if user_id is None:
        user = User(
            username=f"lc_{suffix}",
            email=f"lc_{suffix}@testpilot.ai",
            password_hash="hash",
            role=role,
        )
        db.add(user)
        db.flush()
    else:
        user = db.get(User, user_id)
        assert user is not None

    app = Application(
        owner_id=user.user_id,
        application_name=f"LC App {suffix}",
        application_url="https://authorized-app.example.com",
        application_type="web",
    )
    db.add(app)
    db.flush()

    proj = Project(
        user_id=user.user_id,
        application_id=app.application_id,
        project_name=f"LC Project {suffix}",
    )
    db.add(proj)
    db.flush()

    cfg = TestConfiguration(
        project_id=proj.project_id,
        config_name=f"LC Cfg {suffix}",
        virtual_users=2,
        duration_seconds=30,
        test_type="functional",
        ramp_up_seconds=0,
    )
    db.add(cfg)
    db.flush()

    run = TestRun(
        project_id=proj.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 30},
        status=status,
        started_at=datetime.now(timezone.utc) - timedelta(hours=1),
        completed_at=datetime.now(timezone.utc) if status in {"completed", "failed", "cancelled"} else None,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return user, proj, run


def _create_evidence_item(
    db: Session,
    store: LocalEvidenceStore,
    owner: User,
    run_id: uuid.UUID,
    *,
    step_order: int = 1,
    captured_at: Optional[datetime] = None,
    kind: str = "screenshot",
):
    if kind == "screenshot":
        content = f"png-payload-{step_order}".encode("utf-8")
        ext = "png"
        mime = "image/png"
        ev_type = EvidenceType.SCREENSHOT
    else:
        content = f'{{"schema":"testpilot.dom_snapshot.v1","step":{step_order}}}'.encode("utf-8")
        ext = "json"
        mime = "application/json"
        ev_type = EvidenceType.DOM_SNAPSHOT

    stored = store.save_artifact(
        test_run_id=run_id,
        artifact_kind=kind,
        step_order=step_order,
        content=content,
        extension=ext,
        content_type=mime,
    )
    ts = captured_at or datetime.now(timezone.utc)
    ref = EvidenceRef(
        evidence_id=stored.evidence_id,
        evidence_type=ev_type,
        storage_path=stored.storage_path,
        content_type=mime,
        step_id=f"step-{step_order}",
        file_size_bytes=stored.file_size_bytes,
        captured_at=ts,
        metadata={"step_name": f"Step {step_order}"},
    )
    # Persist directly via repository if run status is completed/running/queued without triggering user checks
    rec = EvidenceRepository.create(
        db,
        evidence_id=uuid.UUID(ref.evidence_id),
        test_run_id=run_id,
        evidence_type=ref.evidence_type.value,
        storage_path=ref.storage_path,
        content_type=ref.content_type,
        step_id=ref.step_id,
        file_size_bytes=ref.file_size_bytes,
        captured_at=ts,
        evidence_metadata=ref.metadata,
    )
    db.commit()
    db.refresh(rec)
    return rec


# ---------------------------------------------------------------------------
# Single-Item Deletion, RBAC, Failures & Audit Tests
# ---------------------------------------------------------------------------


def test_api_authorized_deletion_rbac_viewer_missing_and_idempotency(
    client: TestClient, api_db_session: Session, tmp_path: Path, monkeypatch
):
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_del_api")
    client.app.dependency_overrides[get_evidence_store] = lambda: store

    audit_events = []
    monkeypatch.setattr(
        "app.services.evidence_service.log_audit_event",
        lambda action, **kwargs: audit_events.append({"action": action, **kwargs}),
    )

    owner_token, owner_id = _register_and_login(client, "del_owner", "del_owner@testpilot.ai")
    other_token, _ = _register_and_login(client, "del_other", "del_other@testpilot.ai")
    viewer_token, viewer_id = _register_and_login(client, "del_viewer", "del_viewer@testpilot.ai")

    viewer = api_db_session.get(User, viewer_id)
    owner = api_db_session.get(User, owner_id)
    assert viewer and owner
    viewer.role = "viewer"
    api_db_session.commit()

    _, _, run = _seed_run(api_db_session, user_id=owner_id, status="completed")
    ev1 = _create_evidence_item(api_db_session, store, owner, run.test_run_id, step_order=1)
    ev2 = _create_evidence_item(api_db_session, store, owner, run.test_run_id, step_order=2)

    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}
    viewer_headers = {"Authorization": f"Bearer {viewer_token}"}

    # 1. Viewer deletion rejected (403)
    viewer_resp = client.delete(f"/api/v1/evidence/{ev1.evidence_id}", headers=viewer_headers)
    assert viewer_resp.status_code == 403
    assert viewer_resp.json()["error"]["code"] == "INSUFFICIENT_PERMISSIONS"
    assert store.verify_artifact(ev1.storage_path) > 0

    # 2. Cross-user unauthorized deletion returns 404 without leaking existence or deleting
    other_resp = client.delete(f"/api/v1/evidence/{ev1.evidence_id}", headers=other_headers)
    missing_resp = client.delete(f"/api/v1/evidence/{uuid.uuid4()}", headers=other_headers)
    assert other_resp.status_code == 404
    assert missing_resp.status_code == 404
    assert other_resp.json()["error"] == missing_resp.json()["error"]
    assert store.verify_artifact(ev1.storage_path) > 0

    # 3. Missing evidence returns 404
    not_found = client.delete(f"/api/v1/evidence/{uuid.uuid4()}", headers=owner_headers)
    assert not_found.status_code == 404
    assert not_found.json()["error"]["code"] == "EVIDENCE_NOT_FOUND"

    # 4. Authorized deletion succeeds cleanly + idempotent replay via Idempotency-Key
    idem_headers = {**owner_headers, "Idempotency-Key": "del-ev1-key-01"}
    del_ok = client.delete(f"/api/v1/evidence/{ev1.evidence_id}", headers=idem_headers)
    assert del_ok.status_code == 200
    assert del_ok.json()["data"]["deleted"] is True
    assert del_ok.json()["data"]["artifact_deleted"] is True
    assert api_db_session.get(Evidence, ev1.evidence_id) is None
    assert not (store.root_dir / ev1.storage_path).exists()

    # Idempotency-Key replay returns identical 200 response
    replay = client.delete(f"/api/v1/evidence/{ev1.evidence_id}", headers=idem_headers)
    assert replay.status_code == 200
    assert replay.json()["data"] == del_ok.json()["data"]

    # Repeat DELETE without Idempotency-Key returns deterministic 404
    again = client.delete(f"/api/v1/evidence/{ev1.evidence_id}", headers=owner_headers)
    assert again.status_code == 404

    # 5. Service-level ignore_missing=True is also idempotent
    idem_svc = EvidenceService.delete_evidence(
        api_db_session,
        evidence_id=ev1.evidence_id,
        evidence_store=store,
        current_user=owner,
        ignore_missing=True,
    )
    assert idem_svc.deleted is False
    assert idem_svc.already_deleted is True

    # 6. Deleting evidence whose disk artifact is already missing succeeds without orphaned DB record
    assert store.delete_artifact(ev2.storage_path) is True
    del_missing_art = client.delete(f"/api/v1/evidence/{ev2.evidence_id}", headers=owner_headers)
    assert del_missing_art.status_code == 200
    assert del_missing_art.json()["data"]["deleted"] is True
    assert del_missing_art.json()["data"]["artifact_deleted"] is False
    assert api_db_session.get(Evidence, ev2.evidence_id) is None

    # 7. Audit events captured without exposing host paths
    delete_audits = [e for e in audit_events if e["action"] == "EVIDENCE_DELETE" and e["outcome"] == "success"]
    assert len(delete_audits) >= 2
    assert str(store.root_dir) not in str(delete_audits)


def test_deletion_failure_modes_db_error_fs_error_and_active_run_protection(
    api_db_session: Session, tmp_path: Path, monkeypatch
):
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_del_fail")
    owner, _, completed_run = _seed_run(api_db_session, status="completed")
    _, _, running_run = _seed_run(api_db_session, user_id=owner.user_id, status="running")

    ev_active = _create_evidence_item(api_db_session, store, owner, running_run.test_run_id, step_order=1)
    ev_db_fail = _create_evidence_item(api_db_session, store, owner, completed_run.test_run_id, step_order=2)
    ev_fs_fail = _create_evidence_item(api_db_session, store, owner, completed_run.test_run_id, step_order=3)

    # 1. Active run evidence cannot be deleted directly
    with pytest.raises(ConflictError) as active_err:
        EvidenceService.delete_evidence(
            api_db_session,
            evidence_id=ev_active.evidence_id,
            evidence_store=store,
            current_user=owner,
        )
    assert active_err.value.code == "TEST_RUN_ACTIVE"
    assert api_db_session.get(Evidence, ev_active.evidence_id) is not None
    assert store.verify_artifact(ev_active.storage_path) > 0

    # 2. DB failure during deletion rolls back cleanly AND preserves disk file intact
    orig_commit = api_db_session.commit
    monkeypatch.setattr(
        api_db_session,
        "commit",
        lambda: (_ for _ in ()).throw(OperationalError("DELETE", {}, Exception("db down"))),
    )
    with pytest.raises(ServiceUnavailableError) as db_err:
        EvidenceService.delete_evidence(
            api_db_session,
            evidence_id=ev_db_fail.evidence_id,
            evidence_store=store,
            current_user=owner,
        )
    assert db_err.value.code == "DATABASE_UNAVAILABLE"
    monkeypatch.setattr(api_db_session, "commit", orig_commit)
    assert api_db_session.get(Evidence, ev_db_fail.evidence_id) is not None
    assert store.verify_artifact(ev_db_fail.storage_path) > 0

    # 3. Filesystem failure after DB delete marks orphan_pending_cleanup=True and orphan scan recovers it
    orig_del = store.delete_artifact

    def _fail_unlink(path: str) -> bool:
        if path == ev_fs_fail.storage_path:
            raise PermissionError("simulated OS lock on artifact")
        return orig_del(path)

    monkeypatch.setattr(store, "delete_artifact", _fail_unlink)
    fs_res = EvidenceService.delete_evidence(
        api_db_session,
        evidence_id=ev_fs_fail.evidence_id,
        evidence_store=store,
        current_user=owner,
    )
    assert fs_res.deleted is True
    assert fs_res.artifact_deleted is False
    assert fs_res.orphan_pending_cleanup is True
    assert api_db_session.get(Evidence, ev_fs_fail.evidence_id) is None

    # Restore FS deletion and confirm lifecycle reconciliation cleans up the leftover orphan
    monkeypatch.setattr(store, "delete_artifact", orig_del)
    rec_report = EvidenceService.cleanup_orphaned_artifacts(
        api_db_session,
        test_run_id=completed_run.test_run_id,
        evidence_store=store,
        current_user=owner,
        dry_run=False,
    )
    assert ev_fs_fail.storage_path in rec_report.deleted_storage_paths


# ---------------------------------------------------------------------------
# Retention, Active-Run Guard, Dry-Run, Reconciliation & Bounded Batch Tests
# ---------------------------------------------------------------------------


def test_retention_age_active_run_protection_dry_run_reconciliation_and_bounded_batch(
    api_db_session: Session, tmp_path: Path, monkeypatch
):
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_lifecycle")
    now = datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)
    old_ts = now - timedelta(days=45)
    fresh_ts = now - timedelta(days=5)

    audit_events = []
    monkeypatch.setattr(
        "app.services.evidence_service.log_audit_event",
        lambda action, **kwargs: audit_events.append({"action": action, **kwargs}),
    )

    owner, _, done_run = _seed_run(api_db_session, status="completed")
    _, _, active_run = _seed_run(api_db_session, user_id=owner.user_id, status="running")

    # Seed 5 expired evidence items in completed run, 1 fresh item in completed run, 1 old item in active run
    expired_items = [
        _create_evidence_item(api_db_session, store, owner, done_run.test_run_id, step_order=i, captured_at=old_ts)
        for i in range(1, 6)
    ]
    fresh_item = _create_evidence_item(
        api_db_session, store, owner, done_run.test_run_id, step_order=6, captured_at=fresh_ts
    )
    active_old_item = _create_evidence_item(
        api_db_session, store, owner, active_run.test_run_id, step_order=1, captured_at=old_ts
    )
    # 1 DB row whose file is missing from disk (broken link)
    broken_link_item = _create_evidence_item(
        api_db_session, store, owner, done_run.test_run_id, step_order=7, captured_at=fresh_ts
    )
    assert store.delete_artifact(broken_link_item.storage_path) is True

    # 1 orphan on disk for completed run, 1 orphan on disk inside active running run (must be protected!)
    orphan_done = store.save_artifact(
        test_run_id=done_run.test_run_id,
        artifact_kind="dom_snapshot",
        step_order=99,
        content=b'{"orphan":true}',
        extension="json",
        content_type="application/json",
    )
    orphan_active = store.save_artifact(
        test_run_id=active_run.test_run_id,
        artifact_kind="dom_snapshot",
        step_order=98,
        content=b'{"active_orphan":true}',
        extension="json",
        content_type="application/json",
    )

    # 1. Disabled cleanup does nothing
    disabled = EvidenceService.run_lifecycle_cleanup(
        api_db_session,
        evidence_store=store,
        retention_days=30,
        batch_size=10,
        enabled=False,
        now_utc=now,
    )
    assert disabled.enabled is False
    assert disabled.skipped_reason == "cleanup_disabled"
    assert disabled.deleted_evidence_count == 0

    # 2. Retention age = 0 disables expiry while still calculating cutoff=None cleanly
    days, cutoff = EvidenceService.calculate_retention_cutoff(retention_days=0, now_utc=now)
    assert days == 0 and cutoff is None

    # 3. Dry-run identifies expired candidates (bounded to 3), completed-run orphan, broken link, and protects active run
    dry = EvidenceService.run_lifecycle_cleanup(
        api_db_session,
        evidence_store=store,
        retention_days=30,
        batch_size=3,
        dry_run=True,
        enabled=True,
        now_utc=now,
    )
    assert dry.dry_run is True
    assert dry.expired_candidates_count == 3
    assert dry.deleted_evidence_count == 0
    assert dry.deleted_orphans_count == 0
    assert orphan_done.storage_path in dry.orphaned_artifacts_found
    assert orphan_active.storage_path not in dry.orphaned_artifacts_found
    assert broken_link_item.evidence_id in dry.missing_artifact_evidence_ids
    assert dry.active_runs_protected_count >= 1
    assert all(api_db_session.get(Evidence, e.evidence_id) is not None for e in expired_items)

    # 4. Real bounded batch execution (batch_size=2): deletes first 2 expired rows + completed-run orphan
    pass1 = EvidenceService.run_lifecycle_cleanup(
        api_db_session,
        evidence_store=store,
        retention_days=30,
        batch_size=2,
        dry_run=False,
        enabled=True,
        now_utc=now,
    )
    assert pass1.deleted_evidence_count == 2
    assert pass1.deleted_orphans_count == 1
    assert pass1.deleted_orphan_paths == [orphan_done.storage_path]
    assert broken_link_item.evidence_id in pass1.missing_artifact_evidence_ids

    # Active run items & orphan untouched; fresh item untouched; 3 expired rows still remain
    assert api_db_session.get(Evidence, active_old_item.evidence_id) is not None
    assert store.verify_artifact(active_old_item.storage_path) > 0
    assert store.verify_artifact(orphan_active.storage_path) > 0
    assert api_db_session.get(Evidence, fresh_item.evidence_id) is not None
    assert store.verify_artifact(fresh_item.storage_path) > 0

    # Remaining passes finish the rest deterministically and idempotently
    pass2 = EvidenceService.run_lifecycle_cleanup(
        api_db_session, evidence_store=store, retention_days=30, batch_size=2, dry_run=False, enabled=True, now_utc=now
    )
    pass3 = EvidenceService.run_lifecycle_cleanup(
        api_db_session, evidence_store=store, retention_days=30, batch_size=2, dry_run=False, enabled=True, now_utc=now
    )
    pass4_idempotent = EvidenceService.run_lifecycle_cleanup(
        api_db_session, evidence_store=store, retention_days=30, batch_size=2, dry_run=False, enabled=True, now_utc=now
    )
    assert pass2.deleted_evidence_count == 2
    assert pass3.deleted_evidence_count == 1
    assert pass4_idempotent.deleted_evidence_count == 0
    assert pass4_idempotent.deleted_orphans_count == 0
    assert all(api_db_session.get(Evidence, e.evidence_id) is None for e in expired_items)
    assert api_db_session.get(Evidence, active_old_item.evidence_id) is not None

    lifecycle_audits = [e for e in audit_events if e["action"] == "EVIDENCE_LIFECYCLE_CLEANUP"]
    assert len(lifecycle_audits) >= 5
    assert str(store.root_dir) not in str(lifecycle_audits)


def test_background_cleanup_task_lock_isolation_and_dry_run(
    api_db_session: Session, tmp_path: Path, monkeypatch
):
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_celery")
    cache = get_cache_backend()
    cache.reset_memory()
    cache._redis_available = False

    owner, _, done_run = _seed_run(api_db_session, status="completed")
    old_ts = datetime.now(timezone.utc) - timedelta(days=60)
    old_ev = _create_evidence_item(api_db_session, store, owner, done_run.test_run_id, step_order=1, captured_at=old_ts)

    # 1. Concurrent lock prevents overlapping cleanup runs
    held_token = cache.acquire_lock("lock:evidence_cleanup", ttl_seconds=60)
    assert held_token is not None
    skipped = cleanup_evidence_task(
        job_id="cleanup-job-locked",
        retention_days=30,
        batch_size=10,
        dry_run=False,
        evidence_root_dir=str(store.root_dir),
        session_override=api_db_session,
    )
    assert skipped["status"] == "skipped"
    assert skipped["reason"] == "concurrent_cleanup_in_progress"
    assert api_db_session.get(Evidence, old_ev.evidence_id) is not None
    cache.release_lock("lock:evidence_cleanup", held_token)

    # 2. Dry-run executes cleanly via Celery task and releases lock afterward
    dry_res = cleanup_evidence_task(
        job_id="cleanup-job-dry",
        retention_days=30,
        batch_size=10,
        dry_run=True,
        enabled=True,
        evidence_root_dir=str(store.root_dir),
        session_override=api_db_session,
    )
    assert dry_res["status"] == "completed"
    assert dry_res["dry_run"] is True
    assert dry_res["expired_candidates_count"] == 1
    assert dry_res["deleted_evidence_count"] == 0
    assert api_db_session.get(Evidence, old_ev.evidence_id) is not None

    # 3. Real cleanup via Celery task deletes expired record and releases lock
    real_res = cleanup_evidence_task(
        job_id="cleanup-job-real",
        retention_days=30,
        batch_size=10,
        dry_run=False,
        enabled=True,
        evidence_root_dir=str(store.root_dir),
        session_override=api_db_session,
    )
    assert real_res["status"] == "completed"
    assert real_res["deleted_evidence_count"] == 1
    assert api_db_session.get(Evidence, old_ev.evidence_id) is None

    # Lock was released cleanly so another call acquires immediately
    next_token = cache.acquire_lock("lock:evidence_cleanup", ttl_seconds=60)
    assert next_token is not None
    cache.release_lock("lock:evidence_cleanup", next_token)
