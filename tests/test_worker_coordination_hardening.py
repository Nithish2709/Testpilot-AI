"""Phase 4.15: Worker coordination hardening tests for report, export, and cleanup Celery tasks.

Clearly separates unit/concurrency tests from @pytest.mark.integration tests requiring live Redis.
"""

from datetime import datetime, timezone
import json
import time
from unittest.mock import MagicMock, patch
import uuid
import pytest

from app.core.cache import CacheBackend, get_cache_backend, job_store
from app.models import (
    Application,
    Project,
    Report,
    ReportExport,
    TestConfiguration,
    TestRun,
    User,
)
from app.services.report_export_service import LocalReportExportStore
from app.workers.tasks import (
    cleanup_evidence_task,
    cleanup_report_exports_task,
    export_report_task,
    generate_report_task,
)
from tests.integration_fixtures import isolated_redis_namespace

TestConfiguration.__test__ = False
TestRun.__test__ = False


def _seed_report_chain(db_session):
    suffix = uuid.uuid4().hex[:6]
    u = User(username=f"wch_{suffix}", email=f"wch_{suffix}@testpilot.ai", password_hash="h", role="developer")
    db_session.add(u)
    db_session.flush()
    app_row = Application(application_name=f"WCHApp {suffix}", application_url="https://example.com", application_type="web", owner_id=u.user_id)
    db_session.add(app_row)
    db_session.flush()
    proj = Project(user_id=u.user_id, application_id=app_row.application_id, project_name=f"WCHProj {suffix}", status="active")
    db_session.add(proj)
    db_session.flush()
    cfg = TestConfiguration(project_id=proj.project_id, config_name=f"WCHCfg {suffix}", virtual_users=1, duration_seconds=10, test_type="functional", ramp_up_seconds=0)
    db_session.add(cfg)
    db_session.flush()
    run = TestRun(project_id=proj.project_id, config_id=cfg.config_id, configuration_snapshot={}, status="completed", started_at=datetime.now(timezone.utc), completed_at=datetime.now(timezone.utc))
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return u, run


def test_report_export_and_cleanup_tasks_return_json_serializable_and_dedupe(api_db_session, tmp_path):
    _, run = _seed_report_chain(api_db_session)
    cache = get_cache_backend()
    cache.reset_memory()
    cache._redis_available = False

    class _NoopGraph:
        async def ainvoke(self, _s):
            return {"agent_traces": [], "errors": []}

    rep_job = str(uuid.uuid4())
    with patch("app.workers.tasks.build_reporting_graph", return_value=_NoopGraph()):
        r1 = generate_report_task.run(job_id=rep_job, test_run_id=str(run.test_run_id), report_type="json", session_override=api_db_session)
        r2 = generate_report_task.run(job_id=rep_job, test_run_id=str(run.test_run_id), report_type="json", session_override=api_db_session)

    # Strict JSON-serializability verification
    json.dumps(r1)
    json.dumps(r2)
    assert r2.get("deduplicated") is True
    assert r1["report_id"] == r2["report_id"]
    assert api_db_session.query(Report).filter(Report.test_run_id == run.test_run_id).count() == 1

    # Export task + retry deduplication
    exp = ReportExport(report_id=uuid.UUID(r1["report_id"]), export_format="pdf", status="queued")
    api_db_session.add(exp)
    api_db_session.commit()
    exp_store = LocalReportExportStore(root_dir=tmp_path / "wch_exports")
    exp_job = str(uuid.uuid4())
    e1 = export_report_task.run(job_id=exp_job, export_id=str(exp.export_id), report_id=r1["report_id"], export_format="pdf", session_override=api_db_session, export_store_override=exp_store)
    e2 = export_report_task.run(job_id=exp_job, export_id=str(exp.export_id), report_id=r1["report_id"], export_format="pdf", session_override=api_db_session, export_store_override=exp_store)
    json.dumps(e1)
    json.dumps(e2)
    assert e1["status"] == "completed"
    assert e2["status"] == "completed"
    assert api_db_session.query(ReportExport).filter(ReportExport.report_id == uuid.UUID(r1["report_id"])).count() == 1


def test_cleanup_report_exports_concurrent_lock_and_fail_closed(api_db_session, tmp_path):
    cache = get_cache_backend()
    cache.reset_memory()
    cache._redis_available = False
    cache._client = None
    cache._redis_retry_after = time.monotonic() + 3600.0
    try:
        # Active lock held by another worker -> skips cleanly without modifying exports
        tok = cache.acquire_lock("lock:report_export_cleanup", ttl_seconds=60)
        assert tok is not None
        try:
            j_skip = str(uuid.uuid4())
            res_skip = cleanup_report_exports_task.run(
                job_id=j_skip,
                export_root_dir=str(tmp_path / "empty_exp"),
                session_override=api_db_session,
            )
            assert res_skip["status"] == "skipped"
            assert res_skip["reason"] == "concurrent_cleanup_in_progress"
            assert job_store.get_job(j_skip)["status"] == "skipped"
        finally:
            assert cache.release_lock("lock:report_export_cleanup", tok) is True

        # Fail-closed when distributed lock is required and Redis is down
        j_fc = str(uuid.uuid4())
        res_fc = cleanup_report_exports_task.run(
            job_id=j_fc,
            export_root_dir=str(tmp_path / "empty_exp"),
            require_distributed_lock=True,
            session_override=api_db_session,
        )
        assert res_fc["status"] == "failed"
        assert res_fc["reason"] == "distributed_lock_unavailable"
        assert job_store.get_job(j_fc)["status"] == "failed"
    finally:
        cache._redis_available = None
        cache._redis_retry_after = 0.0


def test_export_report_task_closes_owned_db_session_on_failure():
    fake_db = MagicMock()
    fake_factory = MagicMock(return_value=MagicMock(__enter__=MagicMock(return_value=fake_db), __exit__=MagicMock(return_value=False)))
    with (
        patch("app.workers.tasks.get_session_factory", return_value=fake_factory),
        patch("app.services.report_export_service.ReportExportService.execute_export", side_effect=RuntimeError("boom")),
    ):
        j_id = str(uuid.uuid4())
        out = export_report_task.run(
            job_id=j_id,
            export_id=str(uuid.uuid4()),
            report_id=str(uuid.uuid4()),
            export_format="pdf",
        )
    assert out["status"] == "failed"
    assert fake_factory.return_value.__exit__.called is True


def test_cleanup_evidence_task_concurrent_lock_skips(api_db_session, tmp_path):
    cache = get_cache_backend()
    cache.reset_memory()
    cache._redis_available = False
    tok = cache.acquire_lock("lock:evidence_cleanup", ttl_seconds=60)
    assert tok is not None
    try:
        j_id = str(uuid.uuid4())
        res = cleanup_evidence_task.run(
            job_id=j_id,
            evidence_root_dir=str(tmp_path / "ev"),
            session_override=api_db_session,
        )
        assert res["status"] == "skipped"
        assert res["reason"] == "concurrent_cleanup_in_progress"
    finally:
        cache.release_lock("lock:evidence_cleanup", tok) is True


@pytest.mark.integration
def test_real_redis_cleanup_lock_exclusivity():
    with isolated_redis_namespace() as (cache_a, _store, prefix):
        cache_b = CacheBackend(redis_url=cache_a._redis_url)
        lock_key = f"lock:report_export_cleanup:{prefix}"
        tok_a = cache_a.acquire_lock(lock_key, ttl_seconds=30, require_distributed=True)
        assert tok_a is not None
        try:
            assert cache_b.acquire_lock(lock_key, ttl_seconds=30, require_distributed=True) is None
            assert cache_b.release_lock(lock_key, f"{tok_a}-wrong") is False
            assert cache_a.release_lock(lock_key, tok_a) is True
            tok_b = cache_b.acquire_lock(lock_key, ttl_seconds=30, require_distributed=True)
            assert tok_b is not None
            assert cache_b.release_lock(lock_key, tok_b) is True
        finally:
            cache_a.delete(lock_key)
