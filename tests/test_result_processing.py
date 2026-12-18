"""Focused Phase 4.1 tests: unified normalization & persistence for Locust + Playwright results."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
import uuid
import pytest
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.execution import (
    BrowserAction,
    BrowserStepSpec,
    EngineExecutionResult,
    EngineTaskSpec,
    EngineType,
    EvidenceRef,
    EvidenceType,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    LocalEvidenceStore,
    MetricSample,
    StepOutcome,
    StepStatus,
)
from app.models import (
    Application,
    Evidence,
    PerformanceMetric,
    Persona,
    Project,
    SimulationTask,
    TestConfiguration,
    TestResult,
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
from app.services.result_processing_service import ResultProcessingService

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False


def _seed_full_project_graph(db: Session, *, run_status: str = "running", suffix: Optional[str] = None):
    tag = suffix or uuid.uuid4().hex[:8]
    user = User(
        username=f"rp_{tag}",
        email=f"rp_{tag}@testpilot.ai",
        password_hash="hash",
        role="developer",
    )
    db.add(user)
    db.flush()

    app = Application(
        owner_id=user.user_id,
        application_name=f"RP App {tag}",
        application_url="https://authorized-app.example.com",
        application_type="hybrid",
    )
    db.add(app)
    db.flush()

    project = Project(
        user_id=user.user_id,
        application_id=app.application_id,
        project_name=f"RP Project {tag}",
    )
    db.add(project)
    db.flush()

    persona = Persona(
        project_id=project.project_id,
        persona_name="CheckoutShopper",
        user_role="customer",
    )
    workflow = Workflow(
        project_id=project.project_id,
        workflow_name="Checkout Flow",
        steps=[{"step": 1, "action": "navigate", "url": "/"}],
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
        config_name=f"RP Cfg {tag}",
        virtual_users=10,
        duration_seconds=30,
        test_type="combined",
        ramp_up_seconds=0,
    )
    db.add_all([version, cfg])
    db.flush()

    run = TestRun(
        project_id=project.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 10, "duration_seconds": 30},
        status=run_status,
        started_at=datetime.now(timezone.utc) - timedelta(seconds=10),
    )
    db.add(run)
    db.flush()

    sim_task = SimulationTask(
        test_run_id=run.test_run_id,
        persona_id=persona.persona_id,
        workflow_id=workflow.workflow_id,
        workflow_snapshot={"steps": workflow.steps},
        virtual_user_number=1,
        execution_engine="playwright",
        status="running",
    )
    wf_exec = WorkflowExecution(
        test_run_id=run.test_run_id,
        version_id=version.version_id,
        persona_id=persona.persona_id,
        virtual_user_index=1,
        engine_type="playwright",
        status="running",
    )
    db.add_all([sim_task, wf_exec])
    db.commit()
    db.refresh(run)
    return user, project, workflow, sim_task, wf_exec, run


def _make_artifact(store: LocalEvidenceStore, run_id: uuid.UUID, kind: str, step_order: int):
    if kind == "screenshot":
        stored = store.save_artifact(
            test_run_id=run_id,
            artifact_kind="screenshot",
            step_order=step_order,
            content=b"\x89PNG\r\n\x1a\nresult_png_bytes",
            extension="png",
            content_type="image/png",
        )
        ev_type = EvidenceType.SCREENSHOT
    else:
        stored = store.save_artifact(
            test_run_id=run_id,
            artifact_kind="dom_snapshot",
            step_order=step_order,
            content=b'{"schema":"testpilot.dom_snapshot.v1","empty":false}',
            extension="json",
            content_type="application/json",
        )
        ev_type = EvidenceType.DOM_SNAPSHOT

    return EvidenceRef(
        evidence_id=stored.evidence_id,
        evidence_type=ev_type,
        storage_path=stored.storage_path,
        content_type=stored.content_type,
        step_id=f"step-{step_order}",
        step_name=f"Step {step_order}",
        file_size_bytes=stored.file_size_bytes,
        captured_at=stored.captured_at,
        metadata={"task_id": "pw-task-1", "step_id": f"step-{step_order}"},
    )


# ---------------------------------------------------------------------------
# Playwright & Locust Persistence Tests
# ---------------------------------------------------------------------------


def test_playwright_success_and_evidence_to_result_association(api_db_session: Session, tmp_path: Path):
    user, project, workflow, sim_task, wf_exec, run = _seed_full_project_graph(api_db_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_pw_ok")

    shot_ref = _make_artifact(store, run.test_run_id, "screenshot", step_order=2)
    dom_ref = _make_artifact(store, run.test_run_id, "dom_snapshot", step_order=3)

    t0 = datetime.now(timezone.utc) - timedelta(seconds=5)
    t1 = t0 + timedelta(seconds=2)

    pw_result = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.COMPLETED,
        started_at=t0,
        completed_at=t1,
        step_outcomes=[
            StepOutcome(
                task_id=str(sim_task.task_id),
                execution_id=wf_exec.execution_id,
                step_id="step-1",
                step_order=1,
                test_name="CheckoutShopper:1:navigate",
                status=StepStatus.PASSED,
                latency_ms=120.5,
                started_at=t0,
                completed_at=t0 + timedelta(milliseconds=121),
                executed_at=t0 + timedelta(milliseconds=121),
            ),
            StepOutcome(
                task_id=str(sim_task.task_id),
                execution_id=wf_exec.execution_id,
                step_id="step-2",
                step_order=2,
                test_name="CheckoutShopper:2:screenshot",
                status=StepStatus.PASSED,
                latency_ms=45.0,
                evidence=[shot_ref],
                started_at=t0 + timedelta(milliseconds=130),
                completed_at=t0 + timedelta(milliseconds=175),
                executed_at=t0 + timedelta(milliseconds=175),
            ),
            StepOutcome(
                task_id=str(sim_task.task_id),
                execution_id=wf_exec.execution_id,
                step_id="step-3",
                step_order=3,
                test_name="CheckoutShopper:3:dom_snapshot",
                status=StepStatus.PASSED,
                latency_ms=33.0,
                evidence=[dom_ref],
                started_at=t0 + timedelta(milliseconds=180),
                completed_at=t0 + timedelta(milliseconds=213),
                executed_at=t0 + timedelta(milliseconds=213),
            ),
        ],
        metrics=[
            MetricSample(metric_name="browser_steps_total", metric_value=3.0, unit="count", labels={"browser_type": "chromium"}),
        ],
        evidence=[shot_ref, dom_ref],
        metadata={"browser_type": "chromium", "headless": True, "allocated_contexts": 1},
    )
    exec_result = ExecutionResult(
        test_run_id=run.test_run_id,
        overall_status=ExecutionStatus.COMPLETED,
        started_at=t0,
        completed_at=t1,
        engines_used=[EngineType.PLAYWRIGHT],
        engine_results={EngineType.PLAYWRIGHT: pw_result},
        total_checks=3,
        passed_checks=3,
        failed_checks=0,
    )
    req = ExecutionRequest(
        test_run_id=run.test_run_id,
        project_id=project.project_id,
        target_base_url="https://authorized-app.example.com",
        tasks=[
            EngineTaskSpec(
                task_id=str(sim_task.task_id),
                workflow_id=workflow.workflow_id,
                engine_type=EngineType.PLAYWRIGHT,
                steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
            )
        ],
    )

    report = ResultProcessingService.process_execution_result(
        api_db_session,
        execution_result=exec_result,
        evidence_store=store,
        execution_request=req,
        current_user=user,
    )

    assert report.run_status == "completed"
    assert report.persisted_results_count == 3
    assert report.persisted_metrics_count == 1
    assert report.persisted_evidence_count == 2

    db_results = TestResultRepository.list_by_run(api_db_session, run.test_run_id)
    assert len(db_results) == 3
    assert all(r.task_id == sim_task.task_id for r in db_results)
    assert all(r.execution_id == wf_exec.execution_id for r in db_results)
    assert all(r.status == "passed" for r in db_results)
    assert db_results[0].actual_value["workflow_id"] == str(workflow.workflow_id)
    assert db_results[0].actual_value["duration_ms"] == 120.5

    # Check Evidence -> TestResult association
    res_by_step = {r.actual_value["step_id"]: r.result_id for r in db_results}
    db_ev = {str(e.evidence_id): e for e in EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id)}
    assert db_ev[shot_ref.evidence_id].result_id == res_by_step["step-2"]
    assert db_ev[dom_ref.evidence_id].result_id == res_by_step["step-3"]


def test_failed_timeout_and_skipped_playwright_steps_persisted(api_db_session: Session):
    user, _, _, _, _, run = _seed_full_project_graph(api_db_session)
    t0 = datetime.now(timezone.utc) - timedelta(seconds=3)
    t1 = t0 + timedelta(seconds=3)

    pw_result = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.FAILED,
        started_at=t0,
        completed_at=t1,
        step_outcomes=[
            StepOutcome(
                task_id="task-fail",
                step_id="step-1",
                step_order=1,
                test_name="Buyer:1:assert_text",
                status=StepStatus.FAILED,
                latency_ms=3005.0,
                error_message="Timeout 3000ms exceeded waiting for element",
                expected_value="Order Confirmed",
                actual_value={"text": "Processing"},
            ),
            StepOutcome(
                task_id="task-fail",
                step_id="step-2",
                step_order=2,
                test_name="Buyer:2:click",
                status=StepStatus.SKIPPED,
                latency_ms=0.0,
                error_message="Skipped due to failure_policy='stop_on_failure' after prior step failure.",
            ),
        ],
        error_message="Timeout 3000ms exceeded waiting for element",
    )

    report = ResultProcessingService.process_engine_result(
        api_db_session,
        test_run_id=run.test_run_id,
        engine_result=pw_result,
        current_user=user,
    )

    assert report.run_status == "failed"
    assert report.persisted_results_count == 2
    by_step = {r.actual_value["step_id"]: r for r in report.test_results}
    assert by_step["step-1"].status == "failed"
    assert by_step["step-1"].actual_value["error_category"] == "timeout"
    assert by_step["step-2"].status == "skipped"
    assert by_step["step-2"].actual_value["error_category"] == "skipped_after_failure"


def test_locust_performance_metrics_without_fabrication(api_db_session: Session):
    user, _, _, _, _, run = _seed_full_project_graph(api_db_session)
    t0 = datetime.now(timezone.utc) - timedelta(seconds=15)
    t1 = t0 + timedelta(seconds=15)

    # Deliberately omit p99_response_time to verify missing metrics are NOT fabricated
    locust_result = EngineExecutionResult(
        engine_type=EngineType.LOCUST,
        status=ExecutionStatus.COMPLETED,
        started_at=t0,
        completed_at=t1,
        step_outcomes=[
            StepOutcome(
                task_id="load-task-1",
                test_name="GET /api/items",
                status=StepStatus.PASSED,
                latency_ms=22.4,
                http_status_code=200,
            )
        ],
        metrics=[
            MetricSample(metric_name="total_requests", metric_value=1200.0, unit="count"),
            MetricSample(metric_name="failed_requests", metric_value=12.0, unit="count"),
            MetricSample(metric_name="throughput", metric_value=80.0, unit="requests_per_second"),
            MetricSample(metric_name="error_rate", metric_value=1.0, unit="percent"),
            MetricSample(metric_name="avg_response_time", metric_value=24.5, unit="ms"),
            MetricSample(metric_name="median_response_time", metric_value=19.0, unit="ms"),
            MetricSample(metric_name="p95_response_time", metric_value=62.3, unit="ms"),
            MetricSample(metric_name="min_response_time", metric_value=4.1, unit="ms"),
            MetricSample(metric_name="max_response_time", metric_value=189.0, unit="ms"),
        ],
        metadata={"requested_virtual_users": 20, "actual_spawned_virtual_users": 20},
    )

    report = ResultProcessingService.process_engine_result(
        api_db_session,
        test_run_id=run.test_run_id,
        engine_result=locust_result,
        current_user=user,
    )

    assert report.persisted_metrics_count == 9
    assert report.persisted_results_count == 1
    db_metrics = PerformanceMetricRepository.list_by_run(api_db_session, run.test_run_id)
    assert len(db_metrics) == 9
    names = {m.metric_name for m in db_metrics}
    assert "p99_response_time" not in names  # Not fabricated when absent!
    by_name = {m.metric_name: m for m in db_metrics}
    assert by_name["throughput"].labels["canonical_metric"] == "requests_per_second"
    assert by_name["throughput"].labels["engine_type"] == "locust"
    assert by_name["throughput"].labels["measurement_interval_seconds"] == 15.0
    assert by_name["throughput"].labels["actual_spawned_virtual_users"] == 20


def test_partial_execution_failure_and_engine_level_error(api_db_session: Session):
    user, _, _, _, _, run = _seed_full_project_graph(api_db_session)
    t0 = datetime.now(timezone.utc) - timedelta(seconds=8)
    t1 = t0 + timedelta(seconds=8)

    pw_ok = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.COMPLETED,
        started_at=t0,
        completed_at=t0 + timedelta(seconds=2),
        step_outcomes=[
            StepOutcome(
                task_id="pw-1",
                step_id="pw-s1",
                step_order=1,
                test_name="PW:1:navigate",
                status=StepStatus.PASSED,
                latency_ms=80.0,
            )
        ],
    )
    locust_crashed = EngineExecutionResult(
        engine_type=EngineType.LOCUST,
        status=ExecutionStatus.FAILED,
        started_at=t0 + timedelta(seconds=2),
        completed_at=t1,
        step_outcomes=[],
        error_message="Locust worker process terminated unexpectedly (exit code 137)",
        metadata={"error_code": "WORKER_CRASHED"},
    )
    exec_res = ExecutionResult(
        test_run_id=run.test_run_id,
        overall_status=ExecutionStatus.PARTIAL,
        started_at=t0,
        completed_at=t1,
        engines_used=[EngineType.PLAYWRIGHT, EngineType.LOCUST],
        engine_results={EngineType.PLAYWRIGHT: pw_ok, EngineType.LOCUST: locust_crashed},
        total_checks=1,
        passed_checks=1,
        failed_checks=0,
    )

    report = ResultProcessingService.process_execution_result(
        api_db_session,
        execution_result=exec_res,
        current_user=user,
    )

    assert report.overall_status == ExecutionStatus.PARTIAL
    assert report.run_status == "completed"
    # 1 Playwright step result + 1 synthetic Locust engine failure TestResult
    assert report.persisted_results_count == 2
    statuses = {r.test_name: r for r in report.test_results}
    assert statuses["PW:1:navigate"].status == "passed"
    assert statuses["locust:engine_execution"].status == "error"
    assert statuses["locust:engine_execution"].actual_value["error_category"] == "worker_crash"


# ---------------------------------------------------------------------------
# Idempotency, Failure Rollback, Missing Run, Invalid Refs, Cancel & Privacy Tests
# ---------------------------------------------------------------------------


def test_duplicate_processing_idempotent_and_strict(api_db_session: Session, tmp_path: Path):
    user, _, _, _, _, run = _seed_full_project_graph(api_db_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_dup")
    shot_ref = _make_artifact(store, run.test_run_id, "screenshot", step_order=1)

    pw_res = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.COMPLETED,
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
        step_outcomes=[
            StepOutcome(
                task_id="t1",
                step_id="step-1",
                step_order=1,
                test_name="Check 1",
                status=StepStatus.PASSED,
                evidence=[shot_ref],
                executed_at=datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc),
            )
        ],
        metrics=[
            MetricSample(
                metric_name="browser_steps_total",
                metric_value=1.0,
                unit="count",
                recorded_at=datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc),
            )
        ],
        evidence=[shot_ref],
    )

    first = ResultProcessingService.process_engine_result(
        api_db_session, test_run_id=run.test_run_id, engine_result=pw_res, evidence_store=store, current_user=user
    )
    assert first.persisted_results_count == 1
    assert first.persisted_metrics_count == 1
    assert first.persisted_evidence_count == 1

    replay = ResultProcessingService.process_engine_result(
        api_db_session,
        test_run_id=run.test_run_id,
        engine_result=pw_res,
        evidence_store=store,
        current_user=user,
        on_duplicate="ignore",
    )
    assert replay.persisted_results_count == 0 and replay.reused_results_count == 1
    assert replay.persisted_metrics_count == 0 and replay.reused_metrics_count == 1
    assert replay.persisted_evidence_count == 0 and replay.reused_evidence_count == 1

    assert len(TestResultRepository.list_by_run(api_db_session, run.test_run_id)) == 1
    assert len(PerformanceMetricRepository.list_by_run(api_db_session, run.test_run_id)) == 1
    assert len(EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id)) == 1

    with pytest.raises(ConflictError) as exc_info:
        ResultProcessingService.process_engine_result(
            api_db_session,
            test_run_id=run.test_run_id,
            engine_result=pw_res,
            evidence_store=store,
            current_user=user,
            on_duplicate="raise",
        )
    assert exc_info.value.code == "DUPLICATE_RESULT_PROCESSING"


def test_atomic_rollback_on_db_failure_or_missing_evidence(api_db_session: Session, tmp_path: Path, monkeypatch):
    user, _, _, _, _, run = _seed_full_project_graph(api_db_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_atomic")

    # 1. Missing artifact rolls back TestResult and PerformanceMetric too (zero partial state!)
    missing_ref = EvidenceRef(
        evidence_id=str(uuid.uuid4()),
        evidence_type=EvidenceType.SCREENSHOT,
        storage_path=f"run-{run.test_run_id}/screenshot_s0001_missing00001.png",
        content_type="image/png",
        step_id="step-1",
    )
    res_missing_ev = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.COMPLETED,
        step_outcomes=[
            StepOutcome(task_id="t1", step_id="step-1", step_order=1, test_name="Step 1", status=StepStatus.PASSED, evidence=[missing_ref])
        ],
        metrics=[MetricSample(metric_name="browser_steps_total", metric_value=1.0, unit="count")],
        evidence=[missing_ref],
    )
    with pytest.raises(ValidationDomainError) as ev_err:
        ResultProcessingService.process_engine_result(
            api_db_session,
            test_run_id=run.test_run_id,
            engine_result=res_missing_ev,
            evidence_store=store,
            current_user=user,
        )
    assert ev_err.value.code == "EVIDENCE_ARTIFACT_MISSING"
    assert TestResultRepository.list_by_run(api_db_session, run.test_run_id) == []
    assert PerformanceMetricRepository.list_by_run(api_db_session, run.test_run_id) == []
    assert EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id) == []

    # 2. DB commit failure rolls back everything and surfaces explicit error
    orig_commit = api_db_session.commit
    monkeypatch.setattr(
        api_db_session,
        "commit",
        lambda: (_ for _ in ()).throw(OperationalError("COMMIT", {}, Exception("db unavailable"))),
    )
    ok_res = EngineExecutionResult(
        engine_type=EngineType.LOCUST,
        status=ExecutionStatus.COMPLETED,
        step_outcomes=[StepOutcome(task_id="t1", test_name="GET /", status=StepStatus.PASSED)],
        metrics=[MetricSample(metric_name="total_requests", metric_value=5.0, unit="count")],
    )
    with pytest.raises(ServiceUnavailableError) as db_err:
        ResultProcessingService.process_engine_result(
            api_db_session, test_run_id=run.test_run_id, engine_result=ok_res, current_user=user
        )
    assert db_err.value.code == "DATABASE_UNAVAILABLE"
    monkeypatch.setattr(api_db_session, "commit", orig_commit)
    assert TestResultRepository.list_by_run(api_db_session, run.test_run_id) == []
    assert PerformanceMetricRepository.list_by_run(api_db_session, run.test_run_id) == []


def test_missing_test_run_and_invalid_task_workflow_associations(api_db_session: Session):
    user, _, _, _, _, run = _seed_full_project_graph(api_db_session)
    _, _, other_workflow, other_task, other_exec, _ = _seed_full_project_graph(api_db_session, suffix="other")

    basic_res = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.COMPLETED,
        step_outcomes=[StepOutcome(task_id="t1", test_name="Step", status=StepStatus.PASSED)],
    )

    # 1. Missing test run -> NotFoundError
    with pytest.raises(NotFoundError) as nf:
        ResultProcessingService.process_engine_result(
            api_db_session, test_run_id=uuid.uuid4(), engine_result=basic_res
        )
    assert nf.value.code == "TEST_RUN_NOT_FOUND"

    # 2. Cross-run SimulationTask -> ValidationDomainError
    with pytest.raises(ValidationDomainError) as bad_task:
        ResultProcessingService.process_engine_result(
            api_db_session,
            test_run_id=run.test_run_id,
            engine_result=basic_res,
            task_id_map={"t1": other_task.task_id},
            current_user=user,
        )
    assert bad_task.value.code == "INVALID_TASK_ASSOCIATION"

    # 3. Cross-run WorkflowExecution -> ValidationDomainError
    with pytest.raises(ValidationDomainError) as bad_exec:
        ResultProcessingService.process_engine_result(
            api_db_session,
            test_run_id=run.test_run_id,
            engine_result=basic_res,
            execution_id_map={"t1": other_exec.execution_id},
            current_user=user,
        )
    assert bad_exec.value.code == "INVALID_WORKFLOW_EXECUTION_ASSOCIATION"

    # 4. Cross-project Workflow -> ValidationDomainError
    with pytest.raises(ValidationDomainError) as bad_wf:
        ResultProcessingService.process_engine_result(
            api_db_session,
            test_run_id=run.test_run_id,
            engine_result=basic_res,
            execution_request=ExecutionRequest(
                test_run_id=run.test_run_id,
                project_id=run.project_id,
                target_base_url="https://authorized-app.example.com",
                tasks=[
                    EngineTaskSpec(
                        task_id="t1",
                        workflow_id=other_workflow.workflow_id,
                        engine_type=EngineType.PLAYWRIGHT,
                        steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
                    )
                ],
            ),
            current_user=user,
        )
    assert bad_wf.value.code == "INVALID_WORKFLOW_ASSOCIATION"


def test_cancelled_execution_and_sensitive_error_redaction(api_db_session: Session):
    user, _, _, _, _, active_run = _seed_full_project_graph(api_db_session, run_status="running")
    _, _, _, _, _, already_cancelled_run = _seed_full_project_graph(
        api_db_session, run_status="cancelled", suffix="cancelled"
    )

    # 1. Non-cancelled result arriving for an already-cancelled DB TestRun is rejected
    stale_ok = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.COMPLETED,
        step_outcomes=[StepOutcome(task_id="t1", test_name="Late Step", status=StepStatus.PASSED)],
    )
    with pytest.raises(ConflictError) as cancel_err:
        ResultProcessingService.process_engine_result(
            api_db_session,
            test_run_id=already_cancelled_run.test_run_id,
            engine_result=stale_ok,
        )
    assert cancel_err.value.code == "TEST_RUN_CANCELLED"

    # 2. Cancelled execution updates TestRun to 'cancelled', records skipped steps, and redacts sensitive errors
    cancelled_res = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.CANCELLED,
        step_outcomes=[
            StepOutcome(
                task_id="t1",
                step_id="s1",
                step_order=1,
                test_name="Auth Step",
                status=StepStatus.FAILED,
                error_message="Request https://alice:SuperPw99@app.example failed with Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig",
                expected_value={"headers": {"Authorization": "Bearer secret_val"}, "status": 200},
                actual_value={"cookie": "session=xyz123", "body": "inline_secret_abc"},
            ),
            StepOutcome(
                task_id="t1",
                step_id="s2",
                step_order=2,
                test_name="Next Step",
                status=StepStatus.SKIPPED,
                error_message="Skipped due to execution cancellation.",
            ),
        ],
        metrics=[
            MetricSample(
                metric_name="browser_steps_total",
                metric_value=2.0,
                unit="count",
                labels={"headers": "Authorization: Bearer leak", "abs_path": "/secret/root"},
            )
        ],
    )

    report = ResultProcessingService.process_engine_result(
        api_db_session,
        test_run_id=active_run.test_run_id,
        engine_result=cancelled_res,
        current_user=user,
        extra_secrets=["inline_secret_abc"],
    )

    assert report.run_status == "cancelled"
    assert report.persisted_results_count == 2
    assert report.persisted_evidence_count == 0
    s1 = report.test_results[0]
    assert "SuperPw99" not in s1.error_message
    assert "eyJhbGciOiJIUzI1NiJ9" not in s1.error_message
    assert s1.expected_value["headers"] == "[REDACTED]"
    assert s1.actual_value["observed_value"]["cookie"] == "[REDACTED]"
    assert s1.actual_value["observed_value"]["body"] == "[REDACTED]"

    m = report.performance_metrics[0]
    assert m.labels["headers"] == "[REDACTED]"
    assert "abs_path" not in m.labels
