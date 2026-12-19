"""Focused Phase 4.3 tests: Celery execution lifecycle, dispatcher, retry policy, and JobStore sync."""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
import uuid
import pytest
from celery.exceptions import Retry
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.cache import get_cache_backend, job_store
from app.core.config import get_settings
from app.core.exceptions import ConflictError, ServiceUnavailableError
from app.execution import (
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    ExecutionEngine,
    ExecutionManager,
    ExecutionStatus,
    LocalEvidenceStore,
    StepOutcome,
    StepStatus,
)
from app.models import (
    Application,
    Persona,
    Project,
    SimulationTask,
    TestConfiguration,
    TestRun,
    User,
    Workflow,
    WorkflowVersion,
)
from app.services.execution_orchestration_service import ExecutionOrchestrationService
from app.services.platform_service import TestRunService
from app.workers.dispatcher import enqueue_async_job
from app.workers.tasks import execute_test_run_task

TestConfiguration.__test__ = False
TestRun.__test__ = False


class _FakeEngine(ExecutionEngine):
    def __init__(
        self,
        engine_type: EngineType,
        execute_fn: Optional[Callable[..., EngineExecutionResult]] = None,
    ) -> None:
        self._engine_type = engine_type
        self._execute_fn = execute_fn
        self.calls = 0
        self.cancelled: List[uuid.UUID] = []

    @property
    def engine_type(self) -> EngineType:
        return self._engine_type

    @property
    def engine_name(self) -> str:
        return f"Fake {self._engine_type.value}"

    def health_check(self) -> EngineHealthStatus:
        return EngineHealthStatus(
            engine_type=self._engine_type,
            engine_name=self.engine_name,
            available=True,
            version="1.0",
        )

    def validate_configuration(self, target_base_url: str, tasks: List[EngineTaskSpec], configuration_snapshot: Dict) -> None:
        return None

    def execute(self, test_run_id: uuid.UUID, target_base_url: str, tasks: List[EngineTaskSpec], configuration_snapshot: Dict) -> EngineExecutionResult:
        self.calls += 1
        if self._execute_fn is not None:
            return self._execute_fn(test_run_id, target_base_url, tasks, configuration_snapshot)
        now = datetime.now(timezone.utc)
        return EngineExecutionResult(
            engine_type=self._engine_type,
            status=ExecutionStatus.COMPLETED,
            started_at=now,
            completed_at=now,
            step_outcomes=[
                StepOutcome(task_id=tasks[0].task_id, test_name="ok", status=StepStatus.PASSED, latency_ms=5.0)
            ],
        )

    def cancel(self, test_run_id: uuid.UUID) -> bool:
        self.cancelled.append(test_run_id)
        return True


def _reset_cache():
    cache = get_cache_backend()
    cache.reset_memory()
    cache._redis_available = False
    return cache


def _seed_celery_run(db: Session, *, status: str = "queued", suffix: Optional[str] = None):
    tag = suffix or uuid.uuid4().hex[:8]
    user = User(
        username=f"cel_{tag}",
        email=f"cel_{tag}@testpilot.ai",
        password_hash="hash",
        role="developer",
    )
    db.add(user)
    db.flush()

    app = Application(
        owner_id=user.user_id,
        application_name=f"Cel App {tag}",
        application_url="https://authorized-app.example.com",
        application_type="hybrid",
    )
    db.add(app)
    db.flush()

    proj = Project(
        user_id=user.user_id,
        application_id=app.application_id,
        project_name=f"Cel Proj {tag}",
    )
    db.add(proj)
    db.flush()

    persona = Persona(project_id=proj.project_id, persona_name="CelPersona", user_role="user")
    wf = Workflow(
        project_id=proj.project_id,
        workflow_name="Cel Flow",
        steps=[{"step_order": 1, "action": "navigate", "url": "/"}],
    )
    db.add_all([persona, wf])
    db.flush()

    ver = WorkflowVersion(workflow_id=wf.workflow_id, version_number=1, steps=wf.steps, status="approved")
    cfg = TestConfiguration(
        project_id=proj.project_id,
        config_name=f"Cel Cfg {tag}",
        virtual_users=2,
        duration_seconds=30,
        test_type="functional",
        ramp_up_seconds=0,
    )
    db.add_all([ver, cfg])
    db.flush()

    run = TestRun(
        project_id=proj.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 30},
        status=status,
        started_at=datetime.now(timezone.utc) if status in {"running", "completed", "failed"} else None,
    )
    db.add(run)
    db.flush()

    sim_task = SimulationTask(
        test_run_id=run.test_run_id,
        persona_id=persona.persona_id,
        workflow_id=wf.workflow_id,
        workflow_snapshot={
            "version_id": str(ver.version_id),
            "persona_name": "CelPersona",
            "virtual_users": 1,
            "steps": [{"step_order": 1, "action": "navigate", "url": "/"}],
        },
        virtual_user_number=1,
        execution_engine="playwright",
        status="queued",
    )
    db.add(sim_task)
    db.commit()
    db.refresh(run)
    return user, proj, cfg, wf, sim_task, run


# ---------------------------------------------------------------------------
# Async Dispatch, Broker Failures & Duplicate Dispatch Tests
# ---------------------------------------------------------------------------


def test_async_dispatch_duplicate_prevention_and_broker_failures(
    api_db_session: Session, monkeypatch
):
    _reset_cache()
    user, proj, cfg, _, _, run = _seed_celery_run(api_db_session)

    dispatched_calls: List[Dict[str, Any]] = []

    class _FakeTask:
        def apply_async(self, kwargs=None, headers=None):
            dispatched_calls.append({"kwargs": kwargs, "headers": headers})

    monkeypatch.setenv("CELERY_TASK_ALWAYS_EAGER", "false")
    get_settings.cache_clear()
    try:
        # 1. Successful async dispatch with JSON-serializable kwargs & correlation_id
        job_id = enqueue_async_job(
            job_type="test_run",
            celery_task=_FakeTask(),
            resource_id=str(run.test_run_id),
            task_kwargs={"test_run_id": str(run.test_run_id)},
            correlation_id="corr-dispatch-1",
            prevent_duplicate_active=True,
            raise_on_dispatch_error=True,
        )
        assert len(dispatched_calls) == 1
        assert dispatched_calls[0]["kwargs"]["correlation_id"] == "corr-dispatch-1"
        assert dispatched_calls[0]["headers"]["correlation_id"] == "corr-dispatch-1"
        stored = job_store.get_job(job_id)
        assert stored is not None and stored["status"] == "queued"

        # 2. Duplicate dispatch while active job is queued is rejected
        with pytest.raises(ConflictError) as dup_err:
            enqueue_async_job(
                job_type="test_run",
                celery_task=_FakeTask(),
                resource_id=str(run.test_run_id),
                task_kwargs={"test_run_id": str(run.test_run_id)},
                prevent_duplicate_active=True,
            )
        assert dup_err.value.code == "DUPLICATE_DISPATCH"

        # 3. Broker unavailable marks JobStore failed (never stuck queued) & TestRun failed
        class _BrokenBrokerTask:
            def apply_async(self, kwargs=None, headers=None):
                raise ConnectionError("redis broker refused connection")

        monkeypatch.setattr("app.services.platform_service.execute_test_run_task", _BrokenBrokerTask())
        with pytest.raises(ServiceUnavailableError) as broker_err:
            TestRunService.start_run(api_db_session, proj.project_id, cfg.config_id, user)
        assert broker_err.value.code == "BROKER_UNAVAILABLE"

        # Verify submission failure without TestRunService also transitions job to failed
        fail_job_id = str(uuid.uuid4())
        with pytest.raises(ServiceUnavailableError):
            enqueue_async_job(
                job_type="test_run",
                celery_task=_BrokenBrokerTask(),
                resource_id=str(uuid.uuid4()),
                task_kwargs={"test_run_id": str(uuid.uuid4())},
                job_id=fail_job_id,
                raise_on_dispatch_error=True,
            )
        failed_job = job_store.get_job(fail_job_id)
        assert failed_job is not None and failed_job["status"] == "failed"
        assert failed_job["result"]["error_category"] == "broker_unavailable"
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Celery Task Execution, Status Mapping, Partial, Failure & Redaction Tests
# ---------------------------------------------------------------------------


def test_celery_task_success_failed_partial_and_secret_redaction(api_db_session: Session, tmp_path: Path):
    _reset_cache()
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_cel")

    # 1. Successful execution + correlation ID propagation + JobStore/TestRun sync
    _, _, _, _, _, run_ok = _seed_celery_run(api_db_session, suffix="ok")
    orch_ok = ExecutionOrchestrationService(ExecutionManager([_FakeEngine(EngineType.PLAYWRIGHT)]))
    res_ok = execute_test_run_task(
        job_id="job-ok",
        test_run_id=str(run_ok.test_run_id),
        correlation_id="corr-ok-123",
        session_override=api_db_session,
        orchestration_service_override=orch_ok,
        evidence_store_override=store,
    )
    assert res_ok["status"] == "completed"
    assert res_ok["run_status"] == "completed"
    assert res_ok["correlation_id"] == "corr-ok-123"
    assert res_ok["execution_id"] is not None
    assert job_store.get_job("job-ok")["status"] == "completed"
    api_db_session.refresh(run_ok)
    assert run_ok.status == "completed"

    # 2. Failed execution + secret redaction in JobStore error
    _, _, _, _, _, run_fail = _seed_celery_run(api_db_session, suffix="fail")
    fail_engine = _FakeEngine(
        EngineType.PLAYWRIGHT,
        execute_fn=lambda *_a: EngineExecutionResult(
            engine_type=EngineType.PLAYWRIGHT,
            status=ExecutionStatus.FAILED,
            error_message="Call failed with Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig",
        ),
    )
    res_fail = execute_test_run_task(
        job_id="job-fail",
        test_run_id=str(run_fail.test_run_id),
        session_override=api_db_session,
        orchestration_service_override=ExecutionOrchestrationService(ExecutionManager([fail_engine])),
        evidence_store_override=store,
    )
    assert res_fail["status"] == "failed"
    assert res_fail["run_status"] == "failed"
    assert "eyJhbGciOiJIUzI1NiJ9" not in str(res_fail)
    assert "eyJhbGciOiJIUzI1NiJ9" not in str(job_store.get_job("job-fail"))
    api_db_session.refresh(run_fail)
    assert run_fail.status == "failed"

    # 3. Partial execution -> JobStore 'partial', TestRun 'completed'
    _, _, _, wf_p, sim_p, run_part = _seed_celery_run(api_db_session, suffix="part")
    # Add second SimulationTask for Locust
    api_db_session.add(
        SimulationTask(
            test_run_id=run_part.test_run_id,
            persona_id=sim_p.persona_id,
            workflow_id=wf_p.workflow_id,
            workflow_snapshot={
                "virtual_users": 1,
                "steps": [{"step_order": 1, "action": "ping", "method": "GET", "target": "/ping"}],
            },
            virtual_user_number=2,
            execution_engine="locust",
            status="queued",
        )
    )
    api_db_session.commit()
    locust_fail = _FakeEngine(
        EngineType.LOCUST,
        execute_fn=lambda *_a: EngineExecutionResult(
            engine_type=EngineType.LOCUST,
            status=ExecutionStatus.FAILED,
            error_message="Locust worker crashed",
        ),
    )
    res_part = execute_test_run_task(
        job_id="job-part",
        test_run_id=str(run_part.test_run_id),
        session_override=api_db_session,
        orchestration_service_override=ExecutionOrchestrationService(
            ExecutionManager([_FakeEngine(EngineType.PLAYWRIGHT), locust_fail])
        ),
        evidence_store_override=store,
    )
    assert res_part["status"] == "partial"
    assert res_part["run_status"] == "completed"
    assert job_store.get_job("job-part")["status"] == "partial"
    api_db_session.refresh(run_part)
    assert run_part.status == "completed"


# ---------------------------------------------------------------------------
# Worker Exception, Retry Policy, Retry Exhaustion & Session Cleanup Tests
# ---------------------------------------------------------------------------


def test_celery_worker_exception_retry_exhaustion_and_session_cleanup(
    api_db_session: Session, tmp_path: Path, monkeypatch
):
    _reset_cache()
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_retry")
    _, _, _, _, _, run = _seed_celery_run(api_db_session, suffix="retry")

    # 1. Unexpected worker exception after run started -> terminal failure (NO blind retry)
    class _ExplodingOrchestrator:
        def orchestrate_test_run(self, *_a, **_kw):
            raise RuntimeError("boom with Bearer secret_token_xyz")

    res_exc = execute_test_run_task(
        job_id="job-exc",
        test_run_id=str(run.test_run_id),
        session_override=api_db_session,
        orchestration_service_override=_ExplodingOrchestrator(),
        evidence_store_override=store,
    )
    assert res_exc["status"] == "failed"
    assert res_exc["error_category"] == "worker_exception"
    assert "secret_token_xyz" not in str(res_exc)

    # 2. Transient DB error BEFORE execution starts -> retryable; retry exhaustion -> failed
    closed_flag = {"closed": 0}

    class _FakeDB:
        def get(self, *_a, **_kw):
            raise OperationalError("SELECT", {}, Exception("temporary db blip"))

        def rollback(self):
            return None

        def close(self):
            closed_flag["closed"] += 1

    monkeypatch.setattr("app.workers.tasks.get_session_factory", lambda: (lambda: _FakeDB()))
    retry_called = {"flag": False}

    def _fake_retry(*_a, **_kw):
        retry_called["flag"] = True
        raise Retry("retrying")

    monkeypatch.setattr(execute_test_run_task, "retry", _fake_retry)
    execute_test_run_task.push_request(retries=0)
    try:
        with pytest.raises(Retry):
            execute_test_run_task(job_id="job-retry-1", test_run_id=str(run.test_run_id))
    finally:
        execute_test_run_task.pop_request()
    assert retry_called["flag"] is True
    assert job_store.get_job("job-retry-1")["status"] == "queued"
    assert closed_flag["closed"] == 1

    # Retry exhaustion -> terminal failure + session still closed
    execute_test_run_task.push_request(retries=execute_test_run_task.max_retries)
    try:
        exhausted = execute_test_run_task(job_id="job-retry-end", test_run_id=str(run.test_run_id))
    finally:
        execute_test_run_task.pop_request()
    assert exhausted["status"] == "failed"
    assert exhausted["retries_exhausted"] is True
    assert job_store.get_job("job-retry-end")["status"] == "failed"
    assert closed_flag["closed"] == 2


# ---------------------------------------------------------------------------
# Queued/Running Cancellation, Duplicate Running Skip & Idempotency Tests
# ---------------------------------------------------------------------------


def test_celery_queued_running_and_repeated_cancellation_and_duplicate_skip(
    api_db_session: Session, tmp_path: Path
):
    _reset_cache()
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_cancel")

    # 1. Queued job cancellation prevents worker execution and syncs JobStore
    user, _, _, _, _, queued_run = _seed_celery_run(api_db_session, status="queued", suffix="qcan")
    job_store.save_job(
        "job-qcan",
        {"job_id": "job-qcan", "job_type": "test_run", "status": "queued", "resource_id": str(queued_run.test_run_id), "updated_at": datetime.now(timezone.utc).isoformat()},
    )
    job_store.set_active_job("test_run", str(queued_run.test_run_id), "job-qcan")

    TestRunService.cancel_run(api_db_session, queued_run.test_run_id, user)
    assert job_store.get_job("job-qcan")["status"] == "cancelled"

    fake_eng = _FakeEngine(EngineType.PLAYWRIGHT)
    skip_res = execute_test_run_task(
        job_id="job-qcan",
        test_run_id=str(queued_run.test_run_id),
        session_override=api_db_session,
        orchestration_service_override=ExecutionOrchestrationService(ExecutionManager([fake_eng])),
        evidence_store_override=store,
    )
    assert skip_res["status"] == "cancelled"
    assert fake_eng.calls == 0

    # 2. Repeated cancellation is idempotent
    TestRunService.cancel_run(api_db_session, queued_run.test_run_id, user)
    api_db_session.refresh(queued_run)
    assert queued_run.status == "cancelled"

    # 3. Running job cancellation delegates through ExecutionOrchestrationService
    user2, _, _, _, _, running_run = _seed_celery_run(api_db_session, status="running", suffix="rcan")
    job_store.save_job(
        "job-rcan",
        {"job_id": "job-rcan", "job_type": "test_run", "status": "running", "resource_id": str(running_run.test_run_id), "updated_at": datetime.now(timezone.utc).isoformat()},
    )
    job_store.set_active_job("test_run", str(running_run.test_run_id), "job-rcan")
    running_eng = _FakeEngine(EngineType.PLAYWRIGHT)
    running_orch = ExecutionOrchestrationService(ExecutionManager([running_eng]))

    TestRunService.cancel_run(
        api_db_session,
        running_run.test_run_id,
        user2,
        orchestration_service=running_orch,
    )
    assert running_run.test_run_id in running_eng.cancelled
    assert job_store.get_job("job-rcan")["status"] == "cancelled"
    api_db_session.refresh(running_run)
    assert running_run.status == "cancelled"

    # 4. Duplicate task execution while TestRun is already 'running' skips cleanly
    _, _, _, _, _, dup_run = _seed_celery_run(api_db_session, status="running", suffix="dup")
    dup_eng = _FakeEngine(EngineType.PLAYWRIGHT)
    dup_res = execute_test_run_task(
        job_id="job-dup",
        test_run_id=str(dup_run.test_run_id),
        session_override=api_db_session,
        orchestration_service_override=ExecutionOrchestrationService(ExecutionManager([dup_eng])),
        evidence_store_override=store,
    )
    assert dup_res["skipped_reason"] == "already_running"
    assert dup_eng.calls == 0
