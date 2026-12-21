"""Phase 4.14 tests: Report export lifecycle, deletion, retention, reconciliation, and migration 0007."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from typing import Dict
from unittest.mock import patch
import uuid
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.api.deps import get_report_export_store
from app.core.cache import get_cache_backend
from app.core.config import get_settings
from app.models import (
    Application,
    Project,
    Report,
    ReportExport,
    TestConfiguration,
    TestRun,
    User,
)
from app.services.report_export_service import (
    LocalReportExportStore,
    ReportExportLifecycleService,
)
from app.workers.tasks import cleanup_report_exports_task

TestConfiguration.__test__ = False
TestRun.__test__ = False

REPO_ROOT = Path(__file__).resolve().parent.parent


def _register_and_login(client, username: str, email: str, password: str = "StrongPass123!") -> tuple[Dict[str, str], uuid.UUID]:
    assert client.post("/api/v1/auth/register", json={"username": username, "email": email, "password": password}).status_code == 201
    r_login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    data = r_login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["user_id"])


def _seed_report(db_session, uid: uuid.UUID) -> Report:
    suffix = uuid.uuid4().hex[:6]
    app_row = Application(application_name=f"LCApp {suffix}", application_url="https://example.com", application_type="web", owner_id=uid)
    db_session.add(app_row)
    db_session.flush()
    proj = Project(user_id=uid, application_id=app_row.application_id, project_name=f"LCProj {suffix}", status="active")
    db_session.add(proj)
    db_session.flush()
    cfg = TestConfiguration(project_id=proj.project_id, config_name=f"LCCfg {suffix}", virtual_users=1, duration_seconds=10, test_type="functional", ramp_up_seconds=0)
    db_session.add(cfg)
    db_session.flush()
    run = TestRun(project_id=proj.project_id, config_id=cfg.config_id, configuration_snapshot={}, status="completed")
    db_session.add(run)
    db_session.flush()
    rep = Report(test_run_id=run.test_run_id, report_type="pdf", storage_path=f"reports/{run.test_run_id}/r_{suffix}.pdf")
    db_session.add(rep)
    db_session.commit()
    db_session.refresh(rep)
    return rep


def test_export_deletion_rbac_active_protection_fs_failure_and_idempotency(client, api_db_session, tmp_path):
    suffix = uuid.uuid4().hex[:6]
    owner_headers, uid = _register_and_login(client, f"lc_o_{suffix}", f"lc_o_{suffix}@testpilot.ai")
    other_headers, _ = _register_and_login(client, f"lc_x_{suffix}", f"lc_x_{suffix}@testpilot.ai")
    viewer_headers, viewer_id = _register_and_login(client, f"lc_v_{suffix}", f"lc_v_{suffix}@testpilot.ai")
    viewer_obj = api_db_session.get(User, viewer_id)
    viewer_obj.role = "viewer"
    api_db_session.commit()

    rep = _seed_report(api_db_session, uid)
    store = LocalReportExportStore(root_dir=tmp_path / "exp_del")
    client.app.dependency_overrides[get_report_export_store] = lambda: store
    try:
        # Completed export with real file
        exp_id = uuid.uuid4()
        rel, size = store.save_export(rep.report_id, exp_id, "pdf", b"%PDF-1.4 sample content")
        exp = ReportExport(
            export_id=exp_id,
            report_id=rep.report_id,
            export_format="pdf",
            storage_path=rel,
            mime_type="application/pdf",
            file_size_bytes=size,
            status="completed",
            completed_at=datetime.now(timezone.utc),
        )
        # Active running export (must be protected from deletion)
        exp_active = ReportExport(
            report_id=rep.report_id,
            export_format="html",
            status="running",
        )
        api_db_session.add_all([exp, exp_active])
        api_db_session.commit()

        # Viewer & cross-project rejected
        assert client.delete(f"/api/v1/reports/{rep.report_id}/exports/{exp_id}", headers=viewer_headers).status_code == 403
        assert client.delete(f"/api/v1/reports/{rep.report_id}/exports/{exp_id}", headers=other_headers).status_code == 403
        assert client.delete(f"/api/v1/reports/{rep.report_id}/exports/{exp_id}").status_code == 401

        # Active export cannot be deleted (409)
        assert client.delete(f"/api/v1/reports/{rep.report_id}/exports/{exp_active.export_id}", headers=owner_headers).status_code == 409

        # Authorized deletion removes artifact and marks deleted
        del_resp = client.delete(f"/api/v1/reports/{rep.report_id}/exports/{exp_id}", headers=owner_headers)
        assert del_resp.status_code == 200
        assert del_resp.json()["data"]["deleted"] is True
        assert del_resp.json()["data"]["artifact_deleted"] is True
        assert store.artifact_exists(rel) is False
        # Original Report record untouched!
        assert api_db_session.get(Report, rep.report_id) is not None
        # Download of deleted export returns 404
        assert client.get(f"/api/v1/reports/{rep.report_id}/exports/{exp_id}/download", headers=owner_headers).status_code == 404

        # Repeated deletion is idempotent
        del_again = client.delete(f"/api/v1/reports/{rep.report_id}/exports/{exp_id}", headers=owner_headers)
        assert del_again.status_code == 200
        assert del_again.json()["data"]["status"] == "deleted"

        # Filesystem deletion failure sets orphan_pending_cleanup=True safely
        exp_fs_id = uuid.uuid4()
        rep2 = _seed_report(api_db_session, uid)
        rel2, size2 = store.save_export(rep2.report_id, exp_fs_id, "pdf", b"%PDF-1.4 fs fail test")
        exp_fs = ReportExport(
            export_id=exp_fs_id,
            report_id=rep2.report_id,
            export_format="pdf",
            storage_path=rel2,
            mime_type="application/pdf",
            file_size_bytes=size2,
            status="completed",
            completed_at=datetime.now(timezone.utc),
        )
        api_db_session.add(exp_fs)
        api_db_session.commit()
        with patch.object(store, "delete_export", side_effect=OSError("Permission denied")):
            fs_resp = client.delete(f"/api/v1/reports/{rep2.report_id}/exports/{exp_fs_id}", headers=owner_headers)
        assert fs_resp.status_code == 200
        assert fs_resp.json()["data"]["orphan_pending_cleanup"] is True
    finally:
        client.app.dependency_overrides.pop(get_report_export_store, None)


def test_export_reconciliation_retention_dry_run_and_celery_task(api_db_session, tmp_path):
    suffix = uuid.uuid4().hex[:6]
    u = User(username=f"rec_{suffix}", email=f"rec_{suffix}@testpilot.ai", password_hash="h", role="developer")
    api_db_session.add(u)
    api_db_session.commit()

    rep_exp = _seed_report(api_db_session, u.user_id)
    rep_miss = _seed_report(api_db_session, u.user_id)
    rep_size = _seed_report(api_db_session, u.user_id)
    rep_stale = _seed_report(api_db_session, u.user_id)
    rep_active = _seed_report(api_db_session, u.user_id)

    store = LocalReportExportStore(root_dir=tmp_path / "rec_store")
    now = datetime.now(timezone.utc)

    # 1) Expired completed export (40 days old)
    id_old = uuid.uuid4()
    rel_old, sz_old = store.save_export(rep_exp.report_id, id_old, "pdf", b"%PDF-old")
    api_db_session.add(ReportExport(export_id=id_old, report_id=rep_exp.report_id, export_format="pdf", storage_path=rel_old, mime_type="application/pdf", file_size_bytes=sz_old, status="completed", created_at=now - timedelta(days=40), completed_at=now - timedelta(days=40)))

    # 2) Completed export with missing file
    api_db_session.add(ReportExport(report_id=rep_miss.report_id, export_format="html", storage_path=f"{rep_miss.report_id.hex}/missing.html", mime_type="text/html; charset=utf-8", file_size_bytes=100, status="completed", created_at=now - timedelta(days=2), completed_at=now - timedelta(days=2)))

    # 3) Completed export with file-size mismatch
    id_sz = uuid.uuid4()
    rel_sz, _ = store.save_export(rep_size.report_id, id_sz, "pdf", b"%PDF-mismatch")
    api_db_session.add(ReportExport(export_id=id_sz, report_id=rep_size.report_id, export_format="pdf", storage_path=rel_sz, mime_type="application/pdf", file_size_bytes=9999, status="completed", created_at=now - timedelta(days=1), completed_at=now - timedelta(days=1)))

    # 4) Stale queued & stale running exports
    api_db_session.add(ReportExport(report_id=rep_stale.report_id, export_format="pdf", status="queued", created_at=now - timedelta(hours=2)))
    api_db_session.add(ReportExport(report_id=rep_stale.report_id, export_format="html", status="running", created_at=now - timedelta(hours=2)))

    # 5) Fresh active queued export (must be protected)
    api_db_session.add(ReportExport(report_id=rep_active.report_id, export_format="pdf", status="queued", created_at=now - timedelta(seconds=10)))

    # 6) Orphan file on disk with no DB row
    store.save_export(uuid.uuid4(), uuid.uuid4(), "html", b"<html>orphan</html>")
    api_db_session.commit()

    # Retention disabled -> skipped
    disabled = ReportExportLifecycleService.run_cleanup_and_reconciliation(api_db_session, export_store=store, enabled=False)
    assert disabled.enabled is False
    assert disabled.skipped_reason == "cleanup_disabled"

    # Dry-run detects everything without mutating DB or deleting files
    dry = ReportExportLifecycleService.run_cleanup_and_reconciliation(api_db_session, export_store=store, retention_days=30, dry_run=True, now=now)
    assert dry.expired_count == 1
    assert len(dry.missing_artifact_export_ids) == 1
    assert len(dry.size_mismatch_export_ids) == 1
    assert len(dry.stale_queued_export_ids) == 1
    assert len(dry.stale_running_export_ids) == 1
    assert len(dry.orphaned_artifacts_found) == 1
    assert dry.active_exports_protected_count == 1
    assert store.artifact_exists(rel_old) is True

    # Live cleanup task expires old export, fails stale queued/running, protects active
    cache = get_cache_backend()
    cache.reset_memory()
    cache._redis_available = False
    live = cleanup_report_exports_task.run(
        job_id=str(uuid.uuid4()),
        retention_days=30,
        batch_size=50,
        dry_run=False,
        export_root_dir=str(store.root_dir),
        session_override=api_db_session,
    )
    assert live["status"] == "completed"
    assert live["expired_count"] == 1
    assert live["deleted_artifacts_count"] == 1
    assert store.artifact_exists(rel_old) is False
    assert api_db_session.get(ReportExport, id_old).status == "expired"

    # Fail-closed when distributed lock is required and Redis is unavailable
    locked_fail = cleanup_report_exports_task.run(
        job_id=str(uuid.uuid4()),
        require_distributed_lock=True,
        export_root_dir=str(store.root_dir),
        session_override=api_db_session,
    )
    assert locked_fail["status"] == "failed"
    assert locked_fail["reason"] == "distributed_lock_unavailable"


def test_pg_migration_0007_upgrade_and_downgrade():
    base_url = os.getenv("TEST_DATABASE_URL") or get_settings().database_url
    if not base_url.startswith("postgresql"):
        pytest.skip("Live PostgreSQL is unavailable; migration 0007 PG verification skipped.")
    try:
        probe = create_engine(base_url, connect_args={"connect_timeout": 2})
        with probe.connect() as conn:
            conn.execute(text("SELECT 1"))
        probe.dispose()
    except Exception:
        pytest.skip("Live PostgreSQL is unavailable; migration 0007 PG verification skipped.")

    db_name = f"testpilot_m0007_{uuid.uuid4().hex[:8]}"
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
            command.upgrade(cfg, "0007_report_export_lifecycle")
            eng = create_engine(test_url)
            try:
                cols = {c["name"] for c in inspect(eng).get_columns("report_exports")}
                assert "expired_at" in cols
            finally:
                eng.dispose()

            command.downgrade(cfg, "0006_report_exports")
            eng2 = create_engine(test_url)
            try:
                cols2 = {c["name"] for c in inspect(eng2).get_columns("report_exports")}
                assert "expired_at" not in cols2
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
