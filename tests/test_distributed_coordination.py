"""Phase 4.5: Distributed execution coordination and integration verification tests.

Tests are explicitly categorized:
- Unit / concurrency tests: run always using isolated in-memory CacheBackend and SQLite DB.
- Real PostgreSQL multi-process tests: run against live PostgreSQL when reachable (skip otherwise).
- Real Redis integration tests: run ONLY against a live Redis server (explicitly skipped when absent).
"""

import concurrent.futures
from datetime import datetime, timezone
import multiprocessing
import time
from typing import List
from unittest.mock import MagicMock, patch
import uuid
import pytest
import redis
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import sessionmaker

from app.core.cache import CacheBackend, JobStore
from app.core.config import get_settings
from app.core.exceptions import ConflictError
from app.models import (
    Application,
    Project,
    TestConfiguration,
    TestResult,
    TestRun,
    User,
)
from app.services.execution_orchestration_service import ExecutionOrchestrationService
from app.services.execution_reconciliation_service import ExecutionReconciliationService
from app.workers.dispatcher import enqueue_async_job

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False


def _redis_is_live(url: str) -> bool:
    try:
        client = redis.Redis.from_url(url, socket_connect_timeout=0.5, socket_timeout=0.5)
        return bool(client.ping())
    except Exception:
        return False


def _postgres_is_live(url: str) -> bool:
    if not url.startswith("postgresql"):
        return False
    try:
        eng = create_engine(url, connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(select(1))
        eng.dispose()
        return True
    except Exception:
        return False


def _make_isolated_cache() -> CacheBackend:
    cache = CacheBackend(redis_url="redis://127.0.0.1:1/0", reconnect_interval_seconds=0.05)
    cache._redis_available = False
    cache._redis_retry_after = time.monotonic() + 3600.0
    return cache


def _pg_worker_claim_transition(db_url: str, test_run_id_str: str, barrier, out_queue) -> None:
    """Independent OS process attempting atomic queued -> running transition in PostgreSQL."""
    engine = create_engine(db_url)
    SessionLocal = sessionmaker(bind=engine)
    run_uuid = uuid.UUID(test_run_id_str)
    try:
        with SessionLocal() as db:
            barrier.wait(timeout=10.0)
            res = db.execute(
                update(TestRun)
                .where(TestRun.test_run_id == run_uuid, TestRun.status == "queued")
                .values(status="running", started_at=datetime.now(timezone.utc))
            )
            db.commit()
            out_queue.put(int(res.rowcount or 0))
    finally:
        engine.dispose()


def _pg_worker_cancel_vs_stale_fail(db_url: str, test_run_id_str: str, mode: str, barrier, out_queue) -> None:
    """Independent OS process racing API cancellation against stale worker fail finalization."""
    engine = create_engine(db_url)
    SessionLocal = sessionmaker(bind=engine)
    run_uuid = uuid.UUID(test_run_id_str)
    try:
        with SessionLocal() as db:
            barrier.wait(timeout=10.0)
            if mode == "cancel":
                res = db.execute(
                    update(TestRun)
                    .where(
                        TestRun.test_run_id == run_uuid,
                        TestRun.status.in_(("queued", "running")),
                    )
                    .values(status="cancelled", completed_at=datetime.now(timezone.utc))
                )
                db.commit()
                out_queue.put(("cancel", int(res.rowcount or 0)))
            else:
                # Simulate stale worker attempting to mark failed after cancellation wins
                time.sleep(0.05)
                ExecutionOrchestrationService._mark_run_failed_if_active(
                    db, run_uuid, datetime.now(timezone.utc)
                )
                db.expire_all()
                row = db.get(TestRun, run_uuid)
                out_queue.put(("stale_fail", row.status if row else None))
    finally:
        engine.dispose()


def _seed_run(db_session, *, status: str = "queued") -> TestRun:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"p45_{suffix}",
        email=f"p45_{suffix}@example.com",
        password_hash="hashed",
        role="developer",
    )
    db_session.add(user)
    db_session.flush()
    app_row = Application(
        application_name=f"App {suffix}",
        application_url="https://example.com",
        application_type="web",
        owner_id=user.user_id,
    )
    db_session.add(app_row)
    db_session.flush()
    proj = Project(
        user_id=user.user_id,
        application_id=app_row.application_id,
        project_name=f"Proj {suffix}",
        status="active",
    )
    db_session.add(proj)
    db_session.flush()
    cfg = TestConfiguration(
        project_id=proj.project_id,
        config_name=f"Cfg {suffix}",
        virtual_users=5,
        duration_seconds=30,
        test_type="load",
        ramp_up_seconds=5,
    )
    db_session.add(cfg)
    db_session.flush()
    run = TestRun(
        project_id=proj.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 5, "duration_seconds": 30, "test_type": "load"},
        status=status,
        started_at=datetime.now(timezone.utc) if status == "running" else None,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


# ---------------------------------------------------------------------------
# Category 1: Unit / Concurrency Verification (no external services required)
# ---------------------------------------------------------------------------

def test_unit_redis_fail_closed_lock_and_reconnect_cooldown():
    cache = CacheBackend(redis_url="redis://127.0.0.1:1/0", reconnect_interval_seconds=0.05)
    # Force unavailable state without waiting on TCP
    cache._mark_redis_unavailable()
    with pytest.raises(RuntimeError, match="Distributed Redis lock backend unavailable"):
        cache.acquire_lock("lock:test_run_exec:strict-1", ttl_seconds=30, require_distributed=True)

    # Simulate cooldown expiry triggering a reconnect attempt
    cache._redis_retry_after = time.monotonic() - 1.0
    fake_client = MagicMock()
    fake_client.ping.return_value = True
    fake_client.set.return_value = True
    with patch("app.core.cache.redis.Redis.from_url", return_value=fake_client):
        assert cache.is_redis_connected() is True
        tok = cache.acquire_lock("lock:test_run_exec:strict-1", ttl_seconds=30, require_distributed=True)
        assert tok is not None
        assert len(tok.split(":")) == 2


def test_unit_concurrent_duplicate_dispatch_only_one_wins():
    cache = _make_isolated_cache()
    store = JobStore(cache)
    fake_task = MagicMock()
    run_id = str(uuid.uuid4())
    successes: List[str] = []
    conflicts = 0

    fake_settings = MagicMock(celery_task_always_eager=False)
    with (
        patch("app.workers.dispatcher.job_store", store),
        patch("app.workers.dispatcher.get_settings", return_value=fake_settings),
    ):
        def _dispatch(_idx: int):
            return enqueue_async_job(
                "test_run",
                fake_task,
                run_id,
                {"test_run_id": run_id},
                prevent_duplicate_active=True,
                raise_on_dispatch_error=True,
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(_dispatch, i) for i in range(6)]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    successes.append(fut.result())
                except ConflictError as exc:
                    assert exc.code == "DUPLICATE_DISPATCH"
                    conflicts += 1

    assert len(successes) == 1
    assert conflicts == 5
    assert fake_task.apply_async.call_count == 1
    assert store.get_active_job("test_run", run_id) == successes[0]


def test_unit_reconciliation_atomic_guard_preserves_cancelled_and_completed(api_db_session):
    cache = _make_isolated_cache()
    store = JobStore(cache)
    run_cancelled = _seed_run(api_db_session, status="cancelled")
    run_completed = _seed_run(api_db_session, status="completed")
    api_db_session.add(
        TestResult(test_run_id=run_completed.test_run_id, test_name="check_1", status="passed")
    )
    api_db_session.commit()

    # Stale job says failed/running while DB already reached terminal state
    j_cancel = str(uuid.uuid4())
    store.save_job(j_cancel, {"job_id": j_cancel, "job_type": "test_run", "status": "running", "resource_id": str(run_cancelled.test_run_id)})
    store.set_active_job("test_run", str(run_cancelled.test_run_id), j_cancel)

    j_done = str(uuid.uuid4())
    store.save_job(j_done, {"job_id": j_done, "job_type": "test_run", "status": "running", "resource_id": str(run_completed.test_run_id)})
    store.set_active_job("test_run", str(run_completed.test_run_id), j_done)

    svc = ExecutionReconciliationService(cache_backend=cache, job_store=store)
    res_c = svc.reconcile_test_run(api_db_session, run_cancelled.test_run_id)
    res_d = svc.reconcile_test_run(api_db_session, run_completed.test_run_id)

    assert res_c.run_status_after == "cancelled"
    assert store.get_job(j_cancel)["status"] == "cancelled"
    assert res_d.run_status_after == "completed"
    assert res_d.preserved_results_count == 1
    assert store.get_job(j_done)["status"] == "completed"


# ---------------------------------------------------------------------------
# Category 2: Real Multi-Process PostgreSQL Integration Tests
# ---------------------------------------------------------------------------

def test_multiprocess_postgres_atomic_queued_to_running_exclusivity():
    settings = get_settings()
    if not _postgres_is_live(settings.database_url):
        pytest.skip("Live PostgreSQL is unavailable in this environment.")

    engine = create_engine(settings.database_url)
    SessionLocal = sessionmaker(bind=engine)
    run_id: uuid.UUID
    user_id = None
    app_id = None
    proj_id = None
    cfg_id = None

    try:
        with SessionLocal() as db:
            run = _seed_run(db, status="queued")
            run_id = run.test_run_id
            proj = db.get(Project, run.project_id)
            user_id = proj.user_id
            app_id = proj.application_id
            proj_id = proj.project_id
            cfg_id = run.config_id

        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2)
        q = ctx.Queue()
        p1 = ctx.Process(target=_pg_worker_claim_transition, args=(settings.database_url, str(run_id), barrier, q))
        p2 = ctx.Process(target=_pg_worker_claim_transition, args=(settings.database_url, str(run_id), barrier, q))
        p1.start()
        p2.start()
        p1.join(timeout=15)
        p2.join(timeout=15)

        results = sorted([q.get(timeout=5), q.get(timeout=5)])
        assert results == [0, 1]  # Exactly one OS process won queued -> running

        with SessionLocal() as db:
            assert db.get(TestRun, run_id).status == "running"
    finally:
        with SessionLocal() as db:
            if proj_id:
                db.execute(TestRun.__table__.delete().where(TestRun.project_id == proj_id))
                db.execute(TestConfiguration.__table__.delete().where(TestConfiguration.config_id == cfg_id))
                db.execute(Project.__table__.delete().where(Project.project_id == proj_id))
            if app_id:
                db.execute(Application.__table__.delete().where(Application.application_id == app_id))
            if user_id:
                db.execute(User.__table__.delete().where(User.user_id == user_id))
            db.commit()
        engine.dispose()


def test_multiprocess_postgres_cancel_wins_over_stale_worker_fail():
    settings = get_settings()
    if not _postgres_is_live(settings.database_url):
        pytest.skip("Live PostgreSQL is unavailable in this environment.")

    engine = create_engine(settings.database_url)
    SessionLocal = sessionmaker(bind=engine)
    user_id = None
    app_id = None
    proj_id = None
    cfg_id = None

    try:
        with SessionLocal() as db:
            run = _seed_run(db, status="running")
            run_id = run.test_run_id
            proj = db.get(Project, run.project_id)
            user_id = proj.user_id
            app_id = proj.application_id
            proj_id = proj.project_id
            cfg_id = run.config_id

        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2)
        q = ctx.Queue()
        p_cancel = ctx.Process(
            target=_pg_worker_cancel_vs_stale_fail,
            args=(settings.database_url, str(run_id), "cancel", barrier, q),
        )
        p_stale = ctx.Process(
            target=_pg_worker_cancel_vs_stale_fail,
            args=(settings.database_url, str(run_id), "stale_fail", barrier, q),
        )
        p_cancel.start()
        p_stale.start()
        p_cancel.join(timeout=15)
        p_stale.join(timeout=15)

        outcomes = dict([q.get(timeout=5), q.get(timeout=5)])
        assert outcomes["cancel"] == 1
        assert outcomes["stale_fail"] == "cancelled"

        with SessionLocal() as db:
            assert db.get(TestRun, run_id).status == "cancelled"
    finally:
        with SessionLocal() as db:
            if proj_id:
                db.execute(TestRun.__table__.delete().where(TestRun.project_id == proj_id))
                db.execute(TestConfiguration.__table__.delete().where(TestConfiguration.config_id == cfg_id))
                db.execute(Project.__table__.delete().where(Project.project_id == proj_id))
            if app_id:
                db.execute(Application.__table__.delete().where(Application.application_id == app_id))
            if user_id:
                db.execute(User.__table__.delete().where(User.user_id == user_id))
            db.commit()
        engine.dispose()


# ---------------------------------------------------------------------------
# Category 3: Real Redis Distributed Lock Integration Tests
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_real_redis_lock_ownership_and_atomic_claim():
    url = get_settings().redis_url
    if not _redis_is_live(url):
        pytest.skip("Real Redis server is not running at configured REDIS_URL; real Redis locking not verified.")

    cache_a = CacheBackend(redis_url=url)
    cache_b = CacheBackend(redis_url=url)
    key = f"lock:test_run_exec:phase45:{uuid.uuid4().hex}"
    tok_a = cache_a.acquire_lock(key, ttl_seconds=30, require_distributed=True)
    assert tok_a is not None
    try:
        # Second independent client cannot acquire active lock
        assert cache_b.acquire_lock(key, ttl_seconds=30, require_distributed=True) is None
        # Stale/wrong token cannot release or renew
        assert cache_b.release_lock(key, f"{tok_a}-wrong") is False
        assert cache_b.renew_lock(key, f"{tok_a}-wrong", ttl_seconds=60) is False
        # Owner can renew and release
        assert cache_a.renew_lock(key, tok_a, ttl_seconds=60) is True
        assert cache_a.release_lock(key, tok_a) is True
    finally:
        cache_a.delete(key)
