"""Phase 4.7: Cross-process cancellation signaling, worker watcher, and reconciliation tests.

Clearly separates unit/in-memory tests from live Redis cross-process tests (which skip
explicitly when Redis is unavailable).
"""

from datetime import datetime, timezone
import threading
import time
from typing import List
from unittest.mock import patch
import uuid
import pytest

from app.core.cache import CacheBackend, JobStore
from app.execution.base import ExecutionEngine
from app.execution.contracts import (
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    ExecutionStatus,
)
from app.execution.manager import ExecutionManager
from app.models import Application, Project, TestConfiguration, TestResult, TestRun, User
from app.services.execution_orchestration_service import ExecutionOrchestrationService
from app.services.execution_reconciliation_service import ExecutionReconciliationService
from tests.integration_fixtures import isolated_redis_namespace

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False


class _BlockingCancelEngine(ExecutionEngine):
    """Lightweight engine double that blocks until cancel() is called or timeout elapses."""

    def __init__(self, engine_type: EngineType) -> None:
        self._engine_type = engine_type
        self.cancel_event = threading.Event()
        self.cancelled_ids: List[uuid.UUID] = []

    @property
    def engine_type(self) -> EngineType:
        return self._engine_type

    @property
    def engine_name(self) -> str:
        return f"Blocking-{self._engine_type.value}"

    def health_check(self) -> EngineHealthStatus:
        return EngineHealthStatus(engine_type=self._engine_type, available=True)

    def validate_configuration(self, target_base_url, tasks, configuration_snapshot) -> None:
        return None

    def execute(self, test_run_id, target_base_url, tasks, configuration_snapshot) -> EngineExecutionResult:
        started = datetime.now(timezone.utc)
        self.cancel_event.wait(timeout=5.0)
        ended = datetime.now(timezone.utc)
        return EngineExecutionResult(
            engine_type=self._engine_type,
            status=ExecutionStatus.CANCELLED if self.cancel_event.is_set() else ExecutionStatus.COMPLETED,
            started_at=started,
            completed_at=ended,
        )

    def cancel(self, test_run_id: uuid.UUID) -> bool:
        self.cancelled_ids.append(test_run_id)
        self.cancel_event.set()
        return True


def _make_memory_cache() -> CacheBackend:
    cache = CacheBackend(redis_url="redis://127.0.0.1:1/0")
    cache._redis_available = False
    cache._redis_retry_after = time.monotonic() + 3600.0
    return cache


def _seed_run(db_session, *, status: str = "queued") -> TestRun:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        username=f"p47_{suffix}",
        email=f"p47_{suffix}@example.com",
        password_hash="hashed",
        role="developer",
    )
    db_session.add(user)
    db_session.flush()
    app_row = Application(
        application_name=f"App {suffix}",
        application_url="https://example.com",
        application_type="hybrid",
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
        started_at=datetime.now(timezone.utc) if status in ("running", "cancelled", "completed") else None,
        completed_at=datetime.now(timezone.utc) if status in ("cancelled", "completed") else None,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


# ---------------------------------------------------------------------------
# Unit & In-Memory Tests
# ---------------------------------------------------------------------------

def test_cancel_signal_ttl_scoping_and_stale_execution_isolation():
    cache = _make_memory_cache()
    run_id = str(uuid.uuid4())
    other_run_id = str(uuid.uuid4())

    # Local fallback returns False (not distributed Redis confirmed)
    assert cache.request_cancellation(run_id, execution_id="exec-old", actor_id="u1", ttl_seconds=60) is False
    assert cache.is_cancellation_requested(run_id, execution_id="exec-old") is True
    # Stale execution_id does NOT cancel a newer execution
    assert cache.is_cancellation_requested(run_id, execution_id="exec-new") is False
    # Unrelated run is unaffected
    assert cache.is_cancellation_requested(other_run_id) is False
    # Clearing with wrong execution_id preserves existing signal
    assert cache.clear_cancellation_signal(run_id, execution_id="exec-new") is False
    assert cache.is_cancellation_requested(run_id, execution_id="exec-old") is True
    # Clearing with matching execution_id removes signal
    assert cache.clear_cancellation_signal(run_id, execution_id="exec-old") is True
    assert cache.get_cancellation_signal(run_id) is None

    # Short TTL expiration
    cache.request_cancellation(run_id, execution_id="exec-ttl", ttl_seconds=1)
    assert cache.is_cancellation_requested(run_id, execution_id="exec-ttl") is True
    time.sleep(1.1)
    assert cache.is_cancellation_requested(run_id, execution_id="exec-ttl") is False


def test_cancel_signal_fails_closed_when_redis_required_and_down():
    cache = _make_memory_cache()
    with pytest.raises(RuntimeError, match="Distributed Redis unavailable"):
        cache.request_cancellation(str(uuid.uuid4()), require_distributed=True)


def test_worker_cancellation_watcher_cancels_locust_and_playwright_engines():
    cache = _make_memory_cache()
    locust_eng = _BlockingCancelEngine(EngineType.LOCUST)
    pw_eng = _BlockingCancelEngine(EngineType.PLAYWRIGHT)
    manager = ExecutionManager(engines=[locust_eng, pw_eng])
    orch = ExecutionOrchestrationService(manager, cancel_poll_interval_seconds=0.05)

    run_id = uuid.uuid4()
    exec_id = "exec-watch-1"
    stop_event = threading.Event()
    watcher = orch._start_cancellation_watcher(
        cache=cache,
        test_run_id=run_id,
        execution_id=exec_id,
        required_engines=[EngineType.LOCUST, EngineType.PLAYWRIGHT],
        stop_event=stop_event,
    )
    try:
        # Simulate another process publishing cancellation signal scoped to exec_id
        cache.request_cancellation(str(run_id), execution_id=exec_id, actor_id="api-proc")
        assert locust_eng.cancel_event.wait(timeout=2.0) is True
        assert pw_eng.cancel_event.wait(timeout=2.0) is True
        assert run_id in locust_eng.cancelled_ids
        assert run_id in pw_eng.cancelled_ids
    finally:
        stop_event.set()
        watcher.join(timeout=1.0)


def test_cancel_test_run_idempotency_and_reconciliation_clears_stale_signal(api_db_session):
    cache = _make_memory_cache()
    store = JobStore(cache)
    run = _seed_run(api_db_session, status="running")
    api_db_session.add(
        TestResult(test_run_id=run.test_run_id, test_name="preserved_step", status="passed")
    )
    api_db_session.commit()

    manager = ExecutionManager(engines=[_BlockingCancelEngine(EngineType.PLAYWRIGHT)])
    orch = ExecutionOrchestrationService(manager)

    with patch("app.services.execution_orchestration_service.get_cache_backend", return_value=cache):
        first = orch.cancel_test_run(api_db_session, test_run_id=run.test_run_id, execution_id="exec-c1")
        assert first.run_status == "cancelled"
        assert first.already_cancelled is False
        assert first.signal_redis_backed is False  # Honest reporting on memory fallback

        repeat = orch.cancel_test_run(api_db_session, test_run_id=run.test_run_id, execution_id="exec-c1")
        assert repeat.run_status == "cancelled"
        assert repeat.already_cancelled is True

    # Reconciliation cleans up stale signal while preserving terminal status and persisted results
    reconciler = ExecutionReconciliationService(cache_backend=cache, job_store=store)
    res = reconciler.reconcile_test_run(api_db_session, run.test_run_id)
    assert res.action == "repaired"
    assert "cleared_stale_cancel_signal" in res.repairs_applied
    assert res.run_status_after == "cancelled"
    assert res.preserved_results_count == 1
    assert cache.get_cancellation_signal(str(run.test_run_id)) is None


# ---------------------------------------------------------------------------
# Real Redis Cross-Process Cancellation Test (skipped when Redis is offline)
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_real_redis_cross_process_cancellation_signal():
    with isolated_redis_namespace() as (cache, _store, prefix):
        other = CacheBackend(redis_url=cache._redis_url)
        run_id = f"{prefix}-run"
        assert cache.request_cancellation(run_id, execution_id="exec-r1", actor_id="api", require_distributed=True) is True
        assert other.is_cancellation_requested(run_id, execution_id="exec-r1") is True
        assert other.is_cancellation_requested(run_id, execution_id="exec-r2") is False
        assert other.clear_cancellation_signal(run_id, execution_id="exec-r1") is True
        assert cache.get_cancellation_signal(run_id) is None
