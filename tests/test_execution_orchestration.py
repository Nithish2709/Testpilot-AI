"""Focused Phase 4.2 tests: ExecutionOrchestrationService connecting ExecutionManager and ResultProcessingService."""

from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Callable, Dict, List, Optional
import uuid
import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.cache import get_cache_backend
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.execution import (
    BrowserAction,
    BrowserStepSpec,
    EngineExecutionFailedError,
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    EvidenceRef,
    EvidenceType,
    ExecutionEngine,
    ExecutionManager,
    ExecutionStatus,
    LocalEvidenceStore,
    MetricSample,
    StepOutcome,
    StepStatus,
    WorkflowStepSpec,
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
    WorkflowExecution,
    WorkflowVersion,
)
from app.repositories.domain import (
    EvidenceRepository,
    PerformanceMetricRepository,
    TestResultRepository,
)
from app.services.execution_orchestration_service import ExecutionOrchestrationService

TestConfiguration.__test__ = False
TestRun.__test__ = False


class _StubEngine(ExecutionEngine):
    """Lightweight test double implementing ExecutionEngine without external network traffic."""

    def __init__(
        self,
        engine_type: EngineType,
        *,
        available: bool = True,
        execute_fn: Optional[Callable[..., EngineExecutionResult]] = None,
    ) -> None:
        self._engine_type = engine_type
        self._available = available
        self._execute_fn = execute_fn
        self.cancelled_run_ids: List[uuid.UUID] = []
        self.execute_calls = 0

    @property
    def engine_type(self) -> EngineType:
        return self._engine_type

    @property
    def engine_name(self) -> str:
        return f"Stub {self._engine_type.value}"

    def health_check(self) -> EngineHealthStatus:
        return EngineHealthStatus(
            engine_type=self._engine_type,
            engine_name=self.engine_name,
            available=self._available,
            version="stub-1.0",
        )

    def validate_configuration(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict,
    ) -> None:
        return None

    def execute(
        self,
        test_run_id: uuid.UUID,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict,
    ) -> EngineExecutionResult:
        self.execute_calls += 1
        if self._execute_fn is not None:
            return self._execute_fn(test_run_id, target_base_url, tasks, configuration_snapshot)
        now = datetime.now(timezone.utc)
        return EngineExecutionResult(
            engine_type=self._engine_type,
            status=ExecutionStatus.COMPLETED,
            started_at=now,
            completed_at=now,
            step_outcomes=[
                StepOutcome(
                    task_id=tasks[0].task_id,
                    step_id=f"{self._engine_type.value}-s1",
                    step_order=1,
                    test_name=f"{self._engine_type.value}:check",
                    status=StepStatus.PASSED,
                    latency_ms=12.0,
                )
            ],
        )

    def cancel(self, test_run_id: uuid.UUID) -> bool:
        self.cancelled_run_ids.append(test_run_id)
        return True


def _seed_orchestration_graph(
    db: Session,
    *,
    run_status: str = "queued",
    role: str = "developer",
    create_sim_task: bool = True,
    engine: str = "playwright",
    suffix: Optional[str] = None,
):
    tag = suffix or uuid.uuid4().hex[:8]
    user = User(
        username=f"orch_{tag}",
        email=f"orch_{tag}@testpilot.ai",
        password_hash="hash",
        role=role,
    )
    db.add(user)
    db.flush()

    app = Application(
        owner_id=user.user_id,
        application_name=f"Orch App {tag}",
        application_url="https://authorized-app.example.com",
        application_type="hybrid",
    )
    db.add(app)
    db.flush()

    project = Project(
        user_id=user.user_id,
        application_id=app.application_id,
        project_name=f"Orch Project {tag}",
    )
    db.add(project)
    db.flush()

    persona = Persona(
        project_id=project.project_id,
        persona_name="OrchPersona",
        user_role="customer",
    )
    workflow = Workflow(
        project_id=project.project_id,
        workflow_name="Orch Flow",
        steps=[{"step_order": 1, "action": "navigate", "url": "/"}],
    )
    db.add_all([persona, workflow])
    db.flush()

    version = WorkflowVersion(
        workflow_id=workflow.workflow_id,
        version_number=1,
        steps=workflow.steps,
        status="approved",
    )
    cfg = TestConfiguration(
        project_id=project.project_id,
        config_name=f"Orch Cfg {tag}",
        virtual_users=5,
        duration_seconds=30,
        test_type="combined",
        ramp_up_seconds=0,
    )
    db.add_all([version, cfg])
    db.flush()

    run = TestRun(
        project_id=project.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 5, "duration_seconds": 30},
        status=run_status,
        started_at=datetime.now(timezone.utc) if run_status in {"running", "completed", "failed"} else None,
    )
    db.add(run)
    db.flush()

    sim_task = None
    if create_sim_task:
        steps = (
            [{"step_order": 1, "action": "navigate", "url": "/"}]
            if engine == "playwright"
            else [{"step_order": 1, "action": "http_request", "method": "GET", "target": "/health"}]
        )
        sim_task = SimulationTask(
            test_run_id=run.test_run_id,
            persona_id=persona.persona_id,
            workflow_id=workflow.workflow_id,
            workflow_snapshot={
                "version_id": str(version.version_id),
                "persona_name": persona.persona_name,
                "virtual_users": 1,
                "steps": steps,
            },
            virtual_user_number=1,
            execution_engine=engine,
            status="queued",
        )
        db.add(sim_task)

    wf_exec = WorkflowExecution(
        test_run_id=run.test_run_id,
        version_id=version.version_id,
        persona_id=persona.persona_id,
        virtual_user_index=1,
        engine_type=engine,
        status="queued",
    )
    db.add(wf_exec)
    db.commit()
    db.refresh(run)
    return user, project, workflow, sim_task, wf_exec, run


def _reset_cache():
    cache = get_cache_backend()
    cache.reset_memory()
    cache._redis_available = False
    return cache


# ---------------------------------------------------------------------------
# Success & Multi-Engine Orchestration Tests
# ---------------------------------------------------------------------------


def test_orchestrate_single_engine_from_persisted_snapshot(api_db_session: Session):
    _reset_cache()
    user, _, _, sim_task, wf_exec, run = _seed_orchestration_graph(api_db_session, engine="playwright")
    orig_snapshot = dict(run.configuration_snapshot)

    pw_engine = _StubEngine(EngineType.PLAYWRIGHT)
    orch = ExecutionOrchestrationService(ExecutionManager([pw_engine]))

    outcome = orch.orchestrate_test_run(
        api_db_session,
        test_run_id=run.test_run_id,
        current_user=user,
        execution_id_map={str(sim_task.task_id): wf_exec.execution_id},
        correlation_id="corr-single-001",
    )

    assert outcome.final_status == ExecutionStatus.COMPLETED
    assert outcome.run_status == "completed"
    assert outcome.correlation_id == "corr-single-001"
    assert outcome.engines_used == [EngineType.PLAYWRIGHT]
    assert outcome.processing_report is not None
    assert outcome.processing_report.persisted_results_count == 1
    assert pw_engine.execute_calls == 1

    api_db_session.refresh(run)
    assert run.status == "completed"
    assert run.configuration_snapshot == orig_snapshot  # Snapshot remains immutable!
    assert run.started_at is not None and run.completed_at is not None

    results = TestResultRepository.list_by_run(api_db_session, run.test_run_id)
    assert len(results) == 1
    assert results[0].task_id == sim_task.task_id
    assert results[0].execution_id == wf_exec.execution_id


def test_orchestrate_multi_engine_success_with_evidence(api_db_session: Session, tmp_path: Path):
    _reset_cache()
    user, _, workflow, _, _, run = _seed_orchestration_graph(api_db_session, create_sim_task=False)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_multi")

    def _pw_exec(run_id, _url, tasks, _snap):
        stored = store.save_artifact(
            test_run_id=run_id,
            artifact_kind="screenshot",
            step_order=1,
            content=b"\x89PNG\r\n\x1a\norch_png",
            extension="png",
            content_type="image/png",
        )
        ev = EvidenceRef(
            evidence_id=stored.evidence_id,
            evidence_type=EvidenceType.SCREENSHOT,
            storage_path=stored.storage_path,
            content_type="image/png",
            step_id="pw-step-1",
            file_size_bytes=stored.file_size_bytes,
            captured_at=stored.captured_at,
        )
        now = datetime.now(timezone.utc)
        return EngineExecutionResult(
            engine_type=EngineType.PLAYWRIGHT,
            status=ExecutionStatus.COMPLETED,
            started_at=now,
            completed_at=now,
            step_outcomes=[
                StepOutcome(
                    task_id=tasks[0].task_id,
                    step_id="pw-step-1",
                    step_order=1,
                    test_name="PW Screenshot",
                    status=StepStatus.PASSED,
                    evidence=[ev],
                )
            ],
            evidence=[ev],
        )

    def _locust_exec(_run_id, _url, tasks, _snap):
        now = datetime.now(timezone.utc)
        return EngineExecutionResult(
            engine_type=EngineType.LOCUST,
            status=ExecutionStatus.COMPLETED,
            started_at=now,
            completed_at=now,
            step_outcomes=[
                StepOutcome(task_id=tasks[0].task_id, test_name="GET /health", status=StepStatus.PASSED, latency_ms=10.0)
            ],
            metrics=[MetricSample(metric_name="total_requests", metric_value=100.0, unit="count")],
        )

    manager = ExecutionManager(
        [
            _StubEngine(EngineType.PLAYWRIGHT, execute_fn=_pw_exec),
            _StubEngine(EngineType.LOCUST, execute_fn=_locust_exec),
        ]
    )
    orch = ExecutionOrchestrationService(manager)
    tasks = [
        EngineTaskSpec(
            task_id="pw-t1",
            workflow_id=workflow.workflow_id,
            engine_type=EngineType.PLAYWRIGHT,
            virtual_users=1,
            steps=[BrowserStepSpec(step_order=1, action=BrowserAction.SCREENSHOT)],
        ),
        EngineTaskSpec(
            task_id="locust-t1",
            workflow_id=workflow.workflow_id,
            engine_type=EngineType.LOCUST,
            virtual_users=2,
            steps=[WorkflowStepSpec(step_order=1, action="http_request", method="GET", target="/health")],
        ),
    ]

    outcome = orch.orchestrate_test_run(
        api_db_session,
        test_run_id=run.test_run_id,
        current_user=user,
        tasks=tasks,
        evidence_store=store,
    )

    assert outcome.final_status == ExecutionStatus.COMPLETED
    assert outcome.run_status == "completed"
    assert set(outcome.engines_used) == {EngineType.PLAYWRIGHT, EngineType.LOCUST}
    assert len(TestResultRepository.list_by_run(api_db_session, run.test_run_id)) == 2
    assert len(PerformanceMetricRepository.list_by_run(api_db_session, run.test_run_id)) == 1
    assert len(EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id)) == 1


# ---------------------------------------------------------------------------
# Engine Failures, Partial Failures, Processing & DB Failures
# ---------------------------------------------------------------------------


def test_orchestrate_engine_failure_and_partial_multi_engine_failure(api_db_session: Session):
    _reset_cache()
    # 1. Single engine failure -> run_status='failed'
    user1, _, _, _, _, run_fail = _seed_orchestration_graph(api_db_session, engine="playwright")
    failing_pw = _StubEngine(
        EngineType.PLAYWRIGHT,
        execute_fn=lambda *_args: (_ for _ in ()).throw(
            EngineExecutionFailedError("browser crashed", engine_type="playwright", error_code="WORKER_CRASHED")
        ),
    )
    orch_fail = ExecutionOrchestrationService(ExecutionManager([failing_pw]))
    out_fail = orch_fail.orchestrate_test_run(api_db_session, test_run_id=run_fail.test_run_id, current_user=user1)
    assert out_fail.final_status == ExecutionStatus.FAILED
    assert out_fail.run_status == "failed"
    assert out_fail.error_category == "worker_crashed"
    api_db_session.refresh(run_fail)
    assert run_fail.status == "failed"

    # 2. Partial multi-engine failure -> PW passed, Locust failed -> overall PARTIAL, run completed with error row
    user2, _, wf2, _, _, run_partial = _seed_orchestration_graph(api_db_session, create_sim_task=False)
    ok_pw = _StubEngine(EngineType.PLAYWRIGHT)
    bad_locust = _StubEngine(
        EngineType.LOCUST,
        execute_fn=lambda *_args: EngineExecutionResult(
            engine_type=EngineType.LOCUST,
            status=ExecutionStatus.FAILED,
            error_message="Locust worker terminated unexpectedly",
        ),
    )
    orch_partial = ExecutionOrchestrationService(ExecutionManager([ok_pw, bad_locust]))
    out_partial = orch_partial.orchestrate_test_run(
        api_db_session,
        test_run_id=run_partial.test_run_id,
        current_user=user2,
        tasks=[
            EngineTaskSpec(
                task_id="pw-p",
                workflow_id=wf2.workflow_id,
                engine_type=EngineType.PLAYWRIGHT,
                steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
            ),
            EngineTaskSpec(
                task_id="loc-p",
                workflow_id=wf2.workflow_id,
                engine_type=EngineType.LOCUST,
                steps=[WorkflowStepSpec(step_order=1, action="http_request", method="GET", target="/")],
            ),
        ],
    )
    assert out_partial.final_status == ExecutionStatus.PARTIAL
    assert out_partial.run_status == "completed"
    res_statuses = {r.status for r in TestResultRepository.list_by_run(api_db_session, run_partial.test_run_id)}
    assert res_statuses == {"passed", "error"}


def test_orchestrate_result_processing_and_db_persistence_failures(
    api_db_session: Session, tmp_path: Path, monkeypatch
):
    _reset_cache()
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_proc_fail")

    # 1. Missing artifact during result processing -> run NOT marked completed (falls back to failed)
    user1, _, _, _, _, run1 = _seed_orchestration_graph(api_db_session, engine="playwright")
    def _missing_ev_exec(run_id, _url, tasks, _snap):
        ghost = EvidenceRef(
            evidence_id=str(uuid.uuid4()),
            evidence_type=EvidenceType.SCREENSHOT,
            storage_path=f"run-{run_id}/screenshot_s0001_ghost0000001.png",
            content_type="image/png",
            step_id="s1",
        )
        return EngineExecutionResult(
            engine_type=EngineType.PLAYWRIGHT,
            status=ExecutionStatus.COMPLETED,
            step_outcomes=[StepOutcome(task_id=tasks[0].task_id, step_id="s1", test_name="Shot", status=StepStatus.PASSED, evidence=[ghost])],
            evidence=[ghost],
        )

    orch1 = ExecutionOrchestrationService(
        ExecutionManager([_StubEngine(EngineType.PLAYWRIGHT, execute_fn=_missing_ev_exec)])
    )
    with pytest.raises(ValidationDomainError) as ev_err:
        orch1.orchestrate_test_run(
            api_db_session, test_run_id=run1.test_run_id, current_user=user1, evidence_store=store
        )
    assert ev_err.value.code == "EVIDENCE_ARTIFACT_MISSING"
    api_db_session.refresh(run1)
    assert run1.status == "failed"
    assert TestResultRepository.list_by_run(api_db_session, run1.test_run_id) == []

    # 2. DB failure during result processing commit -> run NOT marked completed
    user2, _, _, _, _, run2 = _seed_orchestration_graph(api_db_session, engine="playwright")
    orig_commit = api_db_session.commit
    commit_calls = {"n": 0}

    def _fail_second_commit():
        commit_calls["n"] += 1
        if commit_calls["n"] == 2:
            raise OperationalError("COMMIT", {}, Exception("db down"))
        return orig_commit()

    monkeypatch.setattr(api_db_session, "commit", _fail_second_commit)
    orch2 = ExecutionOrchestrationService(ExecutionManager([_StubEngine(EngineType.PLAYWRIGHT)]))
    with pytest.raises(ServiceUnavailableError) as db_err:
        orch2.orchestrate_test_run(api_db_session, test_run_id=run2.test_run_id, current_user=user2)
    assert db_err.value.code == "DATABASE_UNAVAILABLE"
    monkeypatch.setattr(api_db_session, "commit", orig_commit)
    api_db_session.refresh(run2)
    assert run2.status != "completed"


# ---------------------------------------------------------------------------
# Duplicate Dispatch, Cancellation, Stale Result, Invalid State, Timeout & Associations
# ---------------------------------------------------------------------------


def test_orchestrate_duplicate_dispatch_and_invalid_states(api_db_session: Session):
    cache = _reset_cache()
    user, _, _, _, _, queued_run = _seed_orchestration_graph(api_db_session, run_status="queued")
    _, _, _, _, _, running_run = _seed_orchestration_graph(api_db_session, run_status="running")
    _, _, _, _, _, done_run = _seed_orchestration_graph(api_db_session, run_status="completed")

    orch = ExecutionOrchestrationService(ExecutionManager([_StubEngine(EngineType.PLAYWRIGHT)]))

    # Already running -> TEST_RUN_ALREADY_RUNNING
    with pytest.raises(ConflictError) as e_run:
        orch.orchestrate_test_run(api_db_session, test_run_id=running_run.test_run_id)
    assert e_run.value.code == "TEST_RUN_ALREADY_RUNNING"

    # Terminal state -> INVALID_RUN_STATE
    with pytest.raises(ConflictError) as e_done:
        orch.orchestrate_test_run(api_db_session, test_run_id=done_run.test_run_id)
    assert e_done.value.code == "INVALID_RUN_STATE"

    # Cannot cancel completed run -> INVALID_RUN_STATE
    with pytest.raises(ConflictError) as e_cancel_done:
        orch.cancel_test_run(api_db_session, test_run_id=done_run.test_run_id)
    assert e_cancel_done.value.code == "INVALID_RUN_STATE"

    # Active dispatch lock blocks duplicate execution on a queued run
    lock_key = f"lock:test_run_exec:{queued_run.test_run_id}"
    tok = cache.acquire_lock(lock_key, ttl_seconds=60)
    assert tok is not None
    with pytest.raises(ConflictError) as e_lock:
        orch.orchestrate_test_run(api_db_session, test_run_id=queued_run.test_run_id, current_user=user)
    assert e_lock.value.code == "TEST_RUN_ALREADY_RUNNING"
    cache.release_lock(lock_key, tok)


def test_orchestrate_cancellation_propagation_and_stale_result_discard(api_db_session: Session):
    _reset_cache()
    user, _, _, _, _, run_cancel = _seed_orchestration_graph(api_db_session, run_status="running")
    pw_engine = _StubEngine(EngineType.PLAYWRIGHT)
    orch = ExecutionOrchestrationService(ExecutionManager([pw_engine]))

    # Cancel active run -> persists cancelled FIRST and forwards to engine manager
    cancel_out = orch.cancel_test_run(api_db_session, test_run_id=run_cancel.test_run_id, current_user=user)
    assert cancel_out.run_status == "cancelled"
    assert cancel_out.already_cancelled is False
    assert cancel_out.engine_cancel_results == {EngineType.PLAYWRIGHT: True}
    assert run_cancel.test_run_id in pw_engine.cancelled_run_ids

    # Idempotent cancel on already-cancelled run
    cancel_again = orch.cancel_test_run(api_db_session, test_run_id=run_cancel.test_run_id, current_user=user)
    assert cancel_again.already_cancelled is True

    # Stale COMPLETED result arriving after DB run was cancelled during execution is discarded
    user2, _, _, _, _, run_stale = _seed_orchestration_graph(api_db_session, run_status="queued")

    def _exec_then_cancelled(run_id, _url, tasks, _snap):
        # Simulate another request cancelling the run in DB while engine executes
        r = api_db_session.get(TestRun, run_id)
        assert r is not None
        r.status = "cancelled"
        api_db_session.commit()
        now = datetime.now(timezone.utc)
        return EngineExecutionResult(
            engine_type=EngineType.PLAYWRIGHT,
            status=ExecutionStatus.COMPLETED,
            started_at=now,
            completed_at=now,
            step_outcomes=[StepOutcome(task_id=tasks[0].task_id, test_name="Stale Step", status=StepStatus.PASSED)],
        )

    orch_stale = ExecutionOrchestrationService(
        ExecutionManager([_StubEngine(EngineType.PLAYWRIGHT, execute_fn=_exec_then_cancelled)])
    )
    with pytest.raises(ConflictError) as stale_err:
        orch_stale.orchestrate_test_run(api_db_session, test_run_id=run_stale.test_run_id, current_user=user2)
    assert stale_err.value.code == "TEST_RUN_CANCELLED"
    api_db_session.refresh(run_stale)
    assert run_stale.status == "cancelled"
    assert TestResultRepository.list_by_run(api_db_session, run_stale.test_run_id) == []


def test_orchestrate_invalid_task_associations_and_timeout(api_db_session: Session):
    _reset_cache()
    user, _, _, _, _, run = _seed_orchestration_graph(api_db_session, create_sim_task=False)
    _, _, other_wf, other_task, other_exec, _ = _seed_orchestration_graph(api_db_session, suffix="other_orch")

    pw = _StubEngine(EngineType.PLAYWRIGHT)
    orch = ExecutionOrchestrationService(ExecutionManager([pw]))

    # 1. Cross-project Workflow rejected before engine execution
    with pytest.raises(ValidationDomainError) as bad_wf:
        orch.orchestrate_test_run(
            api_db_session,
            test_run_id=run.test_run_id,
            current_user=user,
            tasks=[
                EngineTaskSpec(
                    task_id="t1",
                    workflow_id=other_wf.workflow_id,
                    engine_type=EngineType.PLAYWRIGHT,
                    steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
                )
            ],
        )
    assert bad_wf.value.code == "INVALID_WORKFLOW_ASSOCIATION"
    assert pw.execute_calls == 0

    # 2. Cross-run SimulationTask rejected on a fresh queued run
    user_t, _, wf_t, _, _, run_t = _seed_orchestration_graph(api_db_session, create_sim_task=False, suffix="task_chk")
    with pytest.raises(ValidationDomainError) as bad_task:
        orch.orchestrate_test_run(
            api_db_session,
            test_run_id=run_t.test_run_id,
            current_user=user_t,
            task_id_map={"t1": other_task.task_id},
            tasks=[
                EngineTaskSpec(
                    task_id="t1",
                    workflow_id=wf_t.workflow_id,
                    engine_type=EngineType.PLAYWRIGHT,
                    steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
                )
            ],
        )
    assert bad_task.value.code == "INVALID_TASK_ASSOCIATION"

    # 3. Cross-run WorkflowExecution rejected
    user2, _, wf2, _, _, run2 = _seed_orchestration_graph(api_db_session, create_sim_task=False, suffix="exec_chk")
    with pytest.raises(ValidationDomainError) as bad_exec:
        orch.orchestrate_test_run(
            api_db_session,
            test_run_id=run2.test_run_id,
            current_user=user2,
            execution_id_map={"t2": other_exec.execution_id},
            tasks=[
                EngineTaskSpec(
                    task_id="t2",
                    workflow_id=wf2.workflow_id,
                    engine_type=EngineType.PLAYWRIGHT,
                    steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
                )
            ],
        )
    assert bad_exec.value.code == "INVALID_WORKFLOW_EXECUTION_ASSOCIATION"

    # 4. Orchestration timeout cancels engine and marks a fresh queued run 'failed'
    user3, _, wf3, _, _, run3 = _seed_orchestration_graph(api_db_session, create_sim_task=False, suffix="timeout_chk")

    def _slow_exec(*_args):
        time.sleep(0.5)
        now = datetime.now(timezone.utc)
        return EngineExecutionResult(
            engine_type=EngineType.PLAYWRIGHT,
            status=ExecutionStatus.COMPLETED,
            started_at=now,
            completed_at=now,
        )

    slow_pw = _StubEngine(EngineType.PLAYWRIGHT, execute_fn=_slow_exec)
    orch_slow = ExecutionOrchestrationService(ExecutionManager([slow_pw]))
    with pytest.raises(EngineExecutionFailedError) as timeout_err:
        orch_slow.orchestrate_test_run(
            api_db_session,
            test_run_id=run3.test_run_id,
            current_user=user3,
            execution_timeout_seconds=0.1,
            tasks=[
                EngineTaskSpec(
                    task_id="slow-t1",
                    workflow_id=wf3.workflow_id,
                    engine_type=EngineType.PLAYWRIGHT,
                    steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
                )
            ],
        )
    assert timeout_err.value.error_code == "EXECUTION_TIMEOUT"
    assert run3.test_run_id in slow_pw.cancelled_run_ids
    api_db_session.refresh(run3)
    assert run3.status == "failed"


def test_orchestrate_timeout_cleanup_pending_tracks_lingering_worker(api_db_session: Session):
    """If a timed-out engine ignores cancel beyond grace period, run stays 'running' & locked until exit."""
    cache = _reset_cache()
    import threading

    user, _, wf, _, _, run = _seed_orchestration_graph(api_db_session, create_sim_task=False, suffix="linger")
    release_worker = threading.Event()

    def _stubborn_exec(*_args):
        release_worker.wait(timeout=5.0)
        now = datetime.now(timezone.utc)
        return EngineExecutionResult(
            engine_type=EngineType.PLAYWRIGHT,
            status=ExecutionStatus.COMPLETED,
            started_at=now,
            completed_at=now,
        )

    stubborn = _StubEngine(EngineType.PLAYWRIGHT, execute_fn=_stubborn_exec)
    orch = ExecutionOrchestrationService(ExecutionManager([stubborn]))

    with pytest.raises(EngineExecutionFailedError) as exc_info:
        orch.orchestrate_test_run(
            api_db_session,
            test_run_id=run.test_run_id,
            current_user=user,
            execution_timeout_seconds=0.05,
            timeout_cleanup_grace_seconds=0.05,
            tasks=[
                EngineTaskSpec(
                    task_id="linger-t1",
                    workflow_id=wf.workflow_id,
                    engine_type=EngineType.PLAYWRIGHT,
                    steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
                )
            ],
        )

    assert exc_info.value.error_code == "EXECUTION_TIMEOUT_CLEANUP_PENDING"
    assert run.test_run_id in stubborn.cancelled_run_ids
    assert run.test_run_id in orch.active_timed_out_run_ids()
    # Must NOT mark TestRun 'failed' while background thread is still alive
    api_db_session.refresh(run)
    assert run.status == "running"
    # Dispatch lock stays held until lingering thread exits
    assert cache.acquire_lock(f"lock:test_run_exec:{run.test_run_id}", ttl_seconds=10) is None

    # Allow stubborn worker to exit cleanly and confirm tracking + lock release
    release_worker.set()
    for _ in range(50):
        if run.test_run_id not in orch.active_timed_out_run_ids():
            break
        time.sleep(0.02)
    assert run.test_run_id not in orch.active_timed_out_run_ids()
    tok = cache.acquire_lock(f"lock:test_run_exec:{run.test_run_id}", ttl_seconds=10)
    assert tok is not None
    cache.release_lock(f"lock:test_run_exec:{run.test_run_id}", tok)


def test_orchestrate_multi_engine_cancellation_and_repeated_calls(api_db_session: Session):
    _reset_cache()
    user, _, _, _, _, run = _seed_orchestration_graph(api_db_session, run_status="running", suffix="multi_c")
    pw = _StubEngine(EngineType.PLAYWRIGHT)
    locust = _StubEngine(EngineType.LOCUST)
    orch = ExecutionOrchestrationService(ExecutionManager([pw, locust]))

    first = orch.cancel_test_run(api_db_session, test_run_id=run.test_run_id, current_user=user)
    assert first.run_status == "cancelled"
    assert first.already_cancelled is False
    assert first.engine_cancel_results == {EngineType.PLAYWRIGHT: True, EngineType.LOCUST: True}
    assert run.test_run_id in pw.cancelled_run_ids
    assert run.test_run_id in locust.cancelled_run_ids

    second = orch.cancel_test_run(api_db_session, test_run_id=run.test_run_id, current_user=user)
    assert second.run_status == "cancelled"
    assert second.already_cancelled is True

