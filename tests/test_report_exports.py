"""Phase 4.13 tests: PDF/HTML report export, XSS safety, storage security, API RBAC, and migration 0006."""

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
from app.core.config import get_settings
from app.core.exceptions import ValidationDomainError
from app.models import (
    Application,
    PerformanceMetric,
    Project,
    Report,
    ReportExport,
    TestConfiguration,
    TestResult,
    TestRun,
)
from app.services.report_export_service import LocalReportExportStore, ReportExportService
from app.workers.tasks import export_report_task, generate_report_task

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False

REPO_ROOT = Path(__file__).resolve().parent.parent


def _register_and_login(client, username: str, email: str, password: str = "StrongPass123!") -> tuple[Dict[str, str], uuid.UUID]:
    assert client.post("/api/v1/auth/register", json={"username": username, "email": email, "password": password}).status_code == 201
    r_login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r_login.status_code == 200
    data = r_login.json()["data"]
    return {"Authorization": f"Bearer {data['access_token']}"}, uuid.UUID(data["user"]["user_id"])


def _seed_report_with_intelligence(client, db_session, headers, uid, *, xss_project_name: str | None = None, with_baseline: bool = True):
    suffix = uuid.uuid4().hex[:6]
    app_row = Application(
        application_name=f"ExpApp {suffix}",
        application_url="https://example.com",
        application_type="hybrid",
        owner_id=uid,
    )
    db_session.add(app_row)
    db_session.flush()
    proj = Project(
        user_id=uid,
        application_id=app_row.application_id,
        project_name=xss_project_name or f"ExpProj {suffix}",
        status="active",
    )
    db_session.add(proj)
    db_session.flush()
    cfg = TestConfiguration(
        project_id=proj.project_id,
        config_name=f"ExpCfg {suffix}",
        virtual_users=10,
        duration_seconds=60,
        test_type="load",
        ramp_up_seconds=5,
    )
    db_session.add(cfg)
    db_session.flush()
    now = datetime.now(timezone.utc)
    base_run = TestRun(
        project_id=proj.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 10, "duration_seconds": 60},
        status="completed",
        started_at=now - timedelta(seconds=30),
        completed_at=now - timedelta(seconds=20),
    )
    curr_run = TestRun(
        project_id=proj.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 10, "duration_seconds": 60},
        status="completed",
        started_at=now - timedelta(seconds=15),
        completed_at=now - timedelta(seconds=5),
    )
    db_session.add_all([base_run, curr_run])
    db_session.flush()
    db_session.add_all([
        PerformanceMetric(test_run_id=base_run.test_run_id, metric_name="avg_response_time", metric_value=200.0, unit="ms", labels={}),
        PerformanceMetric(test_run_id=curr_run.test_run_id, metric_name="avg_response_time", metric_value=600.0, unit="ms", labels={}),
        PerformanceMetric(test_run_id=curr_run.test_run_id, metric_name="p95_response_time", metric_value=2500.0, unit="ms", labels={}),
        TestResult(test_run_id=curr_run.test_run_id, test_name="checkout_step", status="failed", actual_value={"workflow_id": "wf-checkout", "step_id": "pay", "duration_ms": 2600.0}),
    ])
    db_session.commit()

    class _NoopGraph:
        async def ainvoke(self, _s):
            return {"agent_traces": [], "errors": []}

    with patch("app.workers.tasks.build_reporting_graph", return_value=_NoopGraph()):
        out = generate_report_task.run(
            job_id=str(uuid.uuid4()),
            test_run_id=str(curr_run.test_run_id),
            report_type="json",
            baseline_run_id=str(base_run.test_run_id) if with_baseline else None,
            session_override=db_session,
        )
    return db_session.get(Report, uuid.UUID(out["report_id"])), curr_run


def test_export_pdf_html_xss_protection_idempotency_and_rbac(client, api_db_session, tmp_path):
    suffix = uuid.uuid4().hex[:6]
    owner_headers, uid = _register_and_login(client, f"exp_o_{suffix}", f"exp_o_{suffix}@testpilot.ai")
    other_headers, _ = _register_and_login(client, f"exp_x_{suffix}", f"exp_x_{suffix}@testpilot.ai")
    rep, _ = _seed_report_with_intelligence(
        client,
        api_db_session,
        owner_headers,
        uid,
        xss_project_name='<script>alert("xss")</script> SafeName',
        with_baseline=True,
    )

    store = LocalReportExportStore(root_dir=tmp_path / "exports")
    client.app.dependency_overrides[get_report_export_store] = lambda: store
    try:
        # Request PDF export (202)
        pdf_req = client.post(f"/api/v1/reports/{rep.report_id}/exports/pdf", headers=owner_headers)
        assert pdf_req.status_code == 202
        pdf_exp_id = pdf_req.json()["data"]["export"]["export_id"]
        pdf_job_id = pdf_req.json()["data"]["job"]["job_id"]

        # Execute worker task for PDF
        pdf_task_out = export_report_task.run(
            job_id=pdf_job_id,
            export_id=pdf_exp_id,
            report_id=str(rep.report_id),
            export_format="pdf",
            session_override=api_db_session,
            export_store_override=store,
        )
        assert pdf_task_out["status"] == "completed"

        # Requesting PDF again reuses existing completed export (no duplicate row)
        pdf_dup = client.post(f"/api/v1/reports/{rep.report_id}/exports/pdf", headers=owner_headers)
        assert pdf_dup.status_code == 202
        assert pdf_dup.json()["data"]["export"]["export_id"] == pdf_exp_id

        # Request & execute HTML export
        html_req = client.post(f"/api/v1/reports/{rep.report_id}/exports/html", headers=owner_headers)
        assert html_req.status_code == 202
        html_exp_id = html_req.json()["data"]["export"]["export_id"]
        html_job_id = html_req.json()["data"]["job"]["job_id"]
        html_task_out = export_report_task.run(
            job_id=html_job_id,
            export_id=html_exp_id,
            report_id=str(rep.report_id),
            export_format="html",
            session_override=api_db_session,
            export_store_override=store,
        )
        assert html_task_out["status"] == "completed"

        # List exports
        lst = client.get(f"/api/v1/reports/{rep.report_id}/exports", headers=owner_headers)
        assert lst.status_code == 200
        assert len(lst.json()["data"]) == 2

        # Download PDF with safe headers
        pdf_dl = client.get(f"/api/v1/reports/{rep.report_id}/exports/{pdf_exp_id}/download", headers=owner_headers)
        assert pdf_dl.status_code == 200
        assert pdf_dl.headers["content-type"] == "application/pdf"
        assert pdf_dl.headers["x-content-type-options"] == "nosniff"
        assert "attachment;" in pdf_dl.headers["content-disposition"]
        assert pdf_dl.content.startswith(b"%PDF-")

        # Download HTML & verify XSS escaped and no external script/CDN
        html_dl = client.get(f"/api/v1/reports/{rep.report_id}/exports/{html_exp_id}/download", headers=owner_headers)
        assert html_dl.status_code == 200
        assert "text/html" in html_dl.headers["content-type"]
        assert "<script>alert" not in html_dl.text
        assert "&lt;script&gt;alert" in html_dl.text
        assert "Regression Findings" in html_dl.text
        assert "Historical Comparison" in html_dl.text

        # Auth & cross-project isolation
        assert client.get(f"/api/v1/reports/{rep.report_id}/exports/{pdf_exp_id}/download").status_code == 401
        assert client.get(f"/api/v1/reports/{rep.report_id}/exports/{pdf_exp_id}/download", headers=other_headers).status_code == 403
        assert client.get(f"/api/v1/reports/{rep.report_id}/exports", headers=other_headers).status_code == 403
    finally:
        client.app.dependency_overrides.pop(get_report_export_store, None)


def test_export_legacy_report_path_traversal_size_limit_and_cleanup(client, api_db_session, tmp_path):
    suffix = uuid.uuid4().hex[:6]
    headers, uid = _register_and_login(client, f"exp_l_{suffix}", f"exp_l_{suffix}@testpilot.ai")
    # Legacy report with NO intelligence snapshot
    app_row = Application(application_name="LegApp", application_url="https://example.com", application_type="web", owner_id=uid)
    api_db_session.add(app_row)
    api_db_session.flush()
    proj = Project(user_id=uid, application_id=app_row.application_id, project_name="LegProj", status="active")
    api_db_session.add(proj)
    api_db_session.flush()
    cfg = TestConfiguration(project_id=proj.project_id, config_name="LegCfg", virtual_users=1, duration_seconds=10, test_type="functional", ramp_up_seconds=0)
    api_db_session.add(cfg)
    api_db_session.flush()
    run = TestRun(project_id=proj.project_id, config_id=cfg.config_id, configuration_snapshot={}, status="completed")
    api_db_session.add(run)
    api_db_session.flush()
    legacy = Report(test_run_id=run.test_run_id, report_type="pdf", storage_path=f"reports/{run.test_run_id}/old.pdf")
    api_db_session.add(legacy)
    api_db_session.commit()

    store = LocalReportExportStore(root_dir=tmp_path / "exp_store", max_bytes=2048)
    # Path traversal rejected
    with pytest.raises(ValidationDomainError):
        store.read_export("../../etc/passwd")
    # Size limit rejected
    with pytest.raises(ValidationDomainError):
        store.save_export(legacy.report_id, uuid.uuid4(), "html", b"x" * 4096)

    # Legacy report exports cleanly (both HTML and PDF) with honest unavailable notice
    exp_html, _ = ReportExportService.request_export(api_db_session, legacy.report_id, "html", api_db_session.get(type(proj), proj.project_id) and None or _user_obj(api_db_session, uid))
    big_store = LocalReportExportStore(root_dir=tmp_path / "big_store")
    done_html = ReportExportService.execute_export(api_db_session, export_id=exp_html.export_id, export_store=big_store)
    assert done_html.status == "completed"
    assert b"No persisted intelligence snapshot" in big_store.read_export(done_html.storage_path)

    # Oversized failure marks export failed and leaves no leftover artifact
    tiny_store = LocalReportExportStore(root_dir=tmp_path / "tiny_store", max_bytes=1024)
    exp_pdf, _ = ReportExportService.request_export(api_db_session, legacy.report_id, "pdf", _user_obj(api_db_session, uid))
    with pytest.raises(ValidationDomainError):
        ReportExportService.execute_export(api_db_session, export_id=exp_pdf.export_id, export_store=tiny_store)
    api_db_session.refresh(exp_pdf)
    assert exp_pdf.status == "failed"
    assert exp_pdf.error_category == "EXPORT_TOO_LARGE"
    assert not list((tmp_path / "tiny_store").rglob("export_*"))


def _user_obj(db_session, uid: uuid.UUID):
    from app.models import User

    return db_session.get(User, uid)


def test_pg_migration_0006_upgrade_and_downgrade():
    base_url = os.getenv("TEST_DATABASE_URL") or get_settings().database_url
    if not base_url.startswith("postgresql"):
        pytest.skip("Live PostgreSQL is unavailable; migration 0006 PG verification skipped.")
    try:
        probe = create_engine(base_url, connect_args={"connect_timeout": 2})
        with probe.connect() as conn:
            conn.execute(text("SELECT 1"))
        probe.dispose()
    except Exception:
        pytest.skip("Live PostgreSQL is unavailable; migration 0006 PG verification skipped.")

    db_name = f"testpilot_m0006_{uuid.uuid4().hex[:8]}"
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
            command.upgrade(cfg, "0006_report_exports")
            eng = create_engine(test_url)
            try:
                insp = inspect(eng)
                assert "report_exports" in insp.get_table_names()
                uniques = {u["name"] for u in insp.get_unique_constraints("report_exports")}
                assert "uq_report_exports_report_format" in uniques
            finally:
                eng.dispose()

            command.downgrade(cfg, "0005_report_intelligence")
            eng2 = create_engine(test_url)
            try:
                assert "report_exports" not in inspect(eng2).get_table_names()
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
