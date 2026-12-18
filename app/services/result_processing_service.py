"""Unified execution result processing layer converting Locust/Playwright outputs to DB entities (Phase 4.1)."""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Tuple
import uuid
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.core.logging import get_logger
from app.core.middleware import log_audit_event
from app.execution.contracts import (
    EngineExecutionResult,
    EngineTaskSpec,
    EngineType,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    MetricSample,
    StepOutcome,
    StepStatus,
)
from app.execution.evidence_store import EvidenceStore
from app.models import (
    PerformanceMetric,
    SimulationTask,
    TestResult,
    TestRun,
    User,
    Workflow,
    WorkflowExecution,
)
from app.repositories.domain import (
    EvidenceRepository,
    PerformanceMetricRepository,
    TestResultRepository,
    TestRunRepository,
)
from app.schemas.execution_reports import (
    EvidenceOut,
    PerformanceMetricOut,
    TestResultOut,
)
from app.services.evidence_service import (
    EvidenceService,
    sanitize_evidence_metadata,
    sanitize_text_secrets,
)
from app.services.platform_service import TestRunService, ensure_writer

logger = get_logger("result_processing")

_RESULT_UUID_NS = uuid.UUID("7f3d42a1-91c8-4c11-9e14-2b8a3f901001")
_METRIC_UUID_NS = uuid.UUID("9a1b6e44-2c5d-4d92-8b30-7c4d1a552002")

_CANONICAL_METRIC_NAMES = {
    "total_requests": "request_count",
    "request_count": "request_count",
    "failed_requests": "failure_count",
    "failure_count": "failure_count",
    "successful_requests": "success_count",
    "throughput": "requests_per_second",
    "requests_per_second": "requests_per_second",
    "rps": "requests_per_second",
    "error_rate": "failure_rate",
    "failure_rate": "failure_rate",
    "avg_response_time": "avg_response_time",
    "median_response_time": "median_response_time",
    "p50_response_time": "median_response_time",
    "response_time_p50": "median_response_time",
    "p95_response_time": "p95_response_time",
    "response_time_p95": "p95_response_time",
    "p99_response_time": "p99_response_time",
    "response_time_p99": "p99_response_time",
    "min_response_time": "min_response_time",
    "max_response_time": "max_response_time",
}


@dataclass(frozen=True)
class NormalizedStepResult:
    """Engine-agnostic normalized test check/outcome ready for TestResult persistence."""

    result_id: uuid.UUID
    test_run_id: uuid.UUID
    task_id: Optional[uuid.UUID]
    execution_id: Optional[uuid.UUID]
    raw_task_id: Optional[str]
    workflow_id: Optional[str]
    step_id: Optional[str]
    step_order: Optional[int]
    engine_type: EngineType
    execution_status: ExecutionStatus
    test_name: str
    status: str
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    duration_ms: Optional[float]
    executed_at: datetime
    error_category: Optional[str]
    error_message: Optional[str]
    expected_value: Optional[Any]
    actual_value: Dict[str, Any]
    evidence_ids: List[str]


@dataclass(frozen=True)
class NormalizedMetricRecord:
    """Engine-agnostic normalized performance metric ready for PerformanceMetric persistence."""

    metric_id: uuid.UUID
    test_run_id: uuid.UUID
    engine_type: EngineType
    metric_name: str
    canonical_metric_name: str
    metric_value: float
    unit: str
    labels: Dict[str, Any]
    recorded_at: datetime


@dataclass(frozen=True)
class NormalizedExecutionBundle:
    """Combined normalized outputs for an execution run before database persistence."""

    test_run_id: uuid.UUID
    overall_status: ExecutionStatus
    engines: List[EngineType]
    results: List[NormalizedStepResult]
    metrics: List[NormalizedMetricRecord]
    step_result_id_by_step_id: Dict[str, uuid.UUID]
    task_result_id_by_task_id: Dict[str, uuid.UUID]


@dataclass(frozen=True)
class ResultProcessingReport:
    """Summary and persisted DTOs produced by ResultProcessingService."""

    test_run_id: uuid.UUID
    overall_status: ExecutionStatus
    run_status: str
    engines_processed: List[EngineType]
    test_results: List[TestResultOut]
    performance_metrics: List[PerformanceMetricOut]
    evidence: List[EvidenceOut]
    persisted_results_count: int
    reused_results_count: int
    persisted_metrics_count: int
    reused_metrics_count: int
    persisted_evidence_count: int
    reused_evidence_count: int


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _safe_rollback(db: Session) -> None:
    try:
        db.rollback()
    except Exception:
        pass


def _classify_error_category(
    *,
    status: str,
    error_message: Optional[str],
    http_status_code: Optional[int] = None,
    error_code: Optional[str] = None,
) -> Optional[str]:
    if status == "passed":
        return None
    haystack = f"{error_code or ''} {error_message or ''}".lower()
    if status == "skipped":
        if "cancel" in haystack:
            return "cancelled"
        if "stop_on_failure" in haystack or "prior step failure" in haystack:
            return "skipped_after_failure"
        return "skipped"
    if "timeout" in haystack or "timed out" in haystack or "exceeded" in haystack and "ms" in haystack:
        return "timeout"
    if "cancel" in haystack:
        return "cancelled"
    if "ssrf" in haystack or "blocked" in haystack:
        return "security_blocked"
    if "crash" in haystack or "terminated unexpectedly" in haystack:
        return "worker_crash"
    if "assertion failed" in haystack or "to_be_visible" in haystack or "to_have_text" in haystack or "to_contain_text" in haystack:
        return "assertion_failure"
    if "navigate" in haystack or "goto" in haystack or "net::" in haystack:
        return "navigation_error"
    if "locator" in haystack or "selector" in haystack or "element" in haystack:
        return "element_error"
    if http_status_code is not None and http_status_code >= 400:
        return "http_error"
    return "execution_error"


def _compute_duration_ms(
    explicit_ms: Optional[float],
    started_at: Optional[datetime],
    completed_at: Optional[datetime],
) -> Optional[float]:
    if explicit_ms is not None:
        return round(max(0.0, float(explicit_ms)), 3)
    s_utc = _ensure_utc(started_at)
    c_utc = _ensure_utc(completed_at)
    if s_utc is not None and c_utc is not None and c_utc >= s_utc:
        return round((c_utc - s_utc).total_seconds() * 1000.0, 3)
    return None


def _extract_safe_engine_context(
    engine_res: EngineExecutionResult,
    *,
    extra_secrets: Sequence[str],
) -> Dict[str, Any]:
    raw_meta = dict(engine_res.metadata or {})
    cleaned = sanitize_evidence_metadata(raw_meta, extra_secrets=extra_secrets)
    keep_keys = (
        "browser_type",
        "headless",
        "failure_policy",
        "allocated_contexts",
        "requested_virtual_users",
        "actual_spawned_virtual_users",
        "configured_virtual_users",
        "allocation_mode",
        "spawning_completed",
        "allocation_verified",
        "total_steps",
        "successful_steps",
        "failed_steps",
        "skipped_steps",
        "worker_status",
        "forced_termination",
    )
    return {k: cleaned[k] for k in keep_keys if k in cleaned}


class ResultProcessingService:
    """Normalizes and persists Locust/Playwright execution outcomes cleanly inside PostgreSQL."""

    @staticmethod
    def _validate_run_and_references(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        overall_status: ExecutionStatus,
        engine_results: Dict[EngineType, EngineExecutionResult],
        execution_request: Optional[ExecutionRequest],
        task_id_map: Optional[Dict[str, uuid.UUID]],
        execution_id_map: Optional[Dict[str, uuid.UUID]],
        current_user: Optional[User],
        strict_task_references: bool,
        strict_workflow_references: bool,
    ) -> Tuple[TestRun, Dict[str, str]]:
        if current_user is not None:
            ensure_writer(current_user)
            run = TestRunService.get_run_or_403(db, test_run_id, current_user)
        else:
            run = TestRunRepository.get_by_id(db, test_run_id)
            if not run:
                raise NotFoundError(code="TEST_RUN_NOT_FOUND", message="The requested test run does not exist.")

        if run.status == "cancelled" and overall_status != ExecutionStatus.CANCELLED:
            raise ConflictError(
                code="TEST_RUN_CANCELLED",
                message="Cannot process non-cancelled execution results for a cancelled test run.",
            )

        workflow_by_task: Dict[str, str] = {}
        if execution_request is not None:
            if execution_request.test_run_id != test_run_id:
                raise ValidationDomainError(
                    code="TEST_RUN_MISMATCH",
                    message="ExecutionRequest.test_run_id does not match target test_run_id.",
                )
            for task in execution_request.tasks:
                workflow_by_task[str(task.task_id)] = str(task.workflow_id)
                wf = db.get(Workflow, task.workflow_id)
                if wf is not None and wf.project_id != run.project_id:
                    raise ValidationDomainError(
                        code="INVALID_WORKFLOW_ASSOCIATION",
                        message="Task workflow belongs to a different project than the target test run.",
                    )
                if strict_workflow_references and wf is None:
                    raise ValidationDomainError(
                        code="INVALID_WORKFLOW_ASSOCIATION",
                        message="Task references a nonexistent workflow.",
                    )

        # Validate explicit task / execution FK associations prior to persistence
        t_map = task_id_map or {}
        for _, sim_task_uuid in t_map.items():
            sim_task = db.get(SimulationTask, sim_task_uuid)
            if sim_task is None or sim_task.test_run_id != test_run_id:
                raise ValidationDomainError(
                    code="INVALID_TASK_ASSOCIATION",
                    message="SimulationTask ID does not exist or belongs to a different test run.",
                )

        e_map = execution_id_map or {}
        for _, exec_uuid in e_map.items():
            wf_exec = db.get(WorkflowExecution, exec_uuid)
            if wf_exec is None or wf_exec.test_run_id != test_run_id:
                raise ValidationDomainError(
                    code="INVALID_WORKFLOW_EXECUTION_ASSOCIATION",
                    message="WorkflowExecution ID does not exist or belongs to a different test run.",
                )

        for engine_res in engine_results.values():
            for outcome in engine_res.step_outcomes:
                if outcome.execution_id is not None:
                    wf_exec = db.get(WorkflowExecution, outcome.execution_id)
                    if wf_exec is None or wf_exec.test_run_id != test_run_id:
                        raise ValidationDomainError(
                            code="INVALID_WORKFLOW_EXECUTION_ASSOCIATION",
                            message="StepOutcome execution_id does not exist or belongs to a different test run.",
                        )

                if outcome.task_id and outcome.task_id not in t_map:
                    try:
                        parsed_tid = uuid.UUID(str(outcome.task_id))
                    except (ValueError, TypeError):
                        parsed_tid = None
                    if parsed_tid is not None:
                        sim_task = db.get(SimulationTask, parsed_tid)
                        if sim_task is not None and sim_task.test_run_id != test_run_id:
                            raise ValidationDomainError(
                                code="INVALID_TASK_ASSOCIATION",
                                message="StepOutcome task_id belongs to a different test run.",
                            )
                        if strict_task_references and sim_task is None:
                            raise ValidationDomainError(
                                code="INVALID_TASK_ASSOCIATION",
                                message="StepOutcome task_id does not reference an existing SimulationTask.",
                            )

        return run, workflow_by_task

    @staticmethod
    def _resolve_step_fk_links(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        outcome: StepOutcome,
        task_id_map: Dict[str, uuid.UUID],
        execution_id_map: Dict[str, uuid.UUID],
    ) -> Tuple[Optional[uuid.UUID], Optional[uuid.UUID]]:
        resolved_task_uuid: Optional[uuid.UUID] = task_id_map.get(outcome.task_id)
        if resolved_task_uuid is None and outcome.task_id:
            try:
                candidate = uuid.UUID(str(outcome.task_id))
            except (ValueError, TypeError):
                candidate = None
            if candidate is not None:
                sim_task = db.get(SimulationTask, candidate)
                if sim_task is not None and sim_task.test_run_id == test_run_id:
                    resolved_task_uuid = sim_task.task_id

        resolved_exec_uuid: Optional[uuid.UUID] = outcome.execution_id or execution_id_map.get(outcome.task_id)
        return resolved_task_uuid, resolved_exec_uuid

    @staticmethod
    def normalize_execution(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        overall_status: ExecutionStatus,
        engine_results: Dict[EngineType, EngineExecutionResult],
        execution_request: Optional[ExecutionRequest] = None,
        workflow_by_task: Optional[Dict[str, str]] = None,
        task_id_map: Optional[Dict[str, uuid.UUID]] = None,
        execution_id_map: Optional[Dict[str, uuid.UUID]] = None,
        extra_secrets: Optional[Iterable[str]] = None,
    ) -> NormalizedExecutionBundle:
        """Normalize heterogeneous engine results into consistent step results and metrics."""
        secret_list = [str(s) for s in (extra_secrets or ()) if s]
        wf_map = dict(workflow_by_task or {})
        if execution_request is not None:
            for t in execution_request.tasks:
                wf_map.setdefault(str(t.task_id), str(t.workflow_id))

        t_map = dict(task_id_map or {})
        e_map = dict(execution_id_map or {})

        normalized_results: List[NormalizedStepResult] = []
        normalized_metrics: List[NormalizedMetricRecord] = []
        step_result_id_by_step_id: Dict[str, uuid.UUID] = {}
        task_result_id_by_task_id: Dict[str, uuid.UUID] = {}

        for engine_type, engine_res in engine_results.items():
            engine_started = _ensure_utc(engine_res.started_at)
            engine_completed = _ensure_utc(engine_res.completed_at)
            interval_seconds: Optional[float] = None
            if engine_started is not None and engine_completed is not None and engine_completed >= engine_started:
                interval_seconds = round((engine_completed - engine_started).total_seconds(), 4)
            engine_ctx = _extract_safe_engine_context(engine_res, extra_secrets=secret_list)

            # Track whether step outcomes already reflect an engine failure
            has_failure_outcome = False

            for idx, outcome in enumerate(engine_res.step_outcomes):
                if outcome.status in (StepStatus.FAILED, StepStatus.ERROR):
                    has_failure_outcome = True

                task_fk, exec_fk = ResultProcessingService._resolve_step_fk_links(
                    db,
                    test_run_id=test_run_id,
                    outcome=outcome,
                    task_id_map=t_map,
                    execution_id_map=e_map,
                )
                wf_id_str = wf_map.get(outcome.task_id)

                s_at = _ensure_utc(outcome.started_at)
                c_at = _ensure_utc(outcome.completed_at)
                ex_at = _ensure_utc(outcome.executed_at) or c_at or engine_completed or datetime.now(timezone.utc)
                duration_ms = _compute_duration_ms(outcome.latency_ms, s_at, c_at)
                sanitized_err = (
                    sanitize_text_secrets(outcome.error_message, extra_secrets=secret_list)
                    if outcome.error_message
                    else None
                )
                err_cat = _classify_error_category(
                    status=outcome.status.value,
                    error_message=sanitized_err,
                    http_status_code=outcome.http_status_code,
                )
                sanitized_expected = (
                    sanitize_evidence_metadata({"val": outcome.expected_value}, extra_secrets=secret_list).get("val")
                    if outcome.expected_value is not None
                    else None
                )
                observed_actual = (
                    sanitize_evidence_metadata({"val": outcome.actual_value}, extra_secrets=secret_list).get("val")
                    if outcome.actual_value is not None
                    else None
                )
                ev_ids = [str(ev.evidence_id) for ev in outcome.evidence]

                actual_payload: Dict[str, Any] = {
                    "engine_type": engine_type.value,
                    "execution_status": engine_res.status.value,
                    "task_id": outcome.task_id,
                    "workflow_id": wf_id_str,
                    "step_id": outcome.step_id,
                    "step_order": outcome.step_order,
                    "started_at": s_at.isoformat() if s_at else None,
                    "completed_at": c_at.isoformat() if c_at else None,
                    "duration_ms": duration_ms,
                    "latency_ms": outcome.latency_ms,
                    "http_status_code": outcome.http_status_code,
                    "error_category": err_cat,
                    "evidence_ids": ev_ids,
                }
                if observed_actual is not None:
                    actual_payload["observed_value"] = observed_actual
                if engine_ctx:
                    actual_payload["engine_metadata"] = engine_ctx

                dedup_seed = "|".join(
                    [
                        str(test_run_id),
                        engine_type.value,
                        str(idx),
                        str(outcome.task_id),
                        str(outcome.step_id or ""),
                        str(outcome.step_order or ""),
                        outcome.test_name,
                        ex_at.isoformat(),
                    ]
                )
                det_result_id = uuid.uuid5(_RESULT_UUID_NS, dedup_seed)

                if outcome.step_id and outcome.step_id not in step_result_id_by_step_id:
                    step_result_id_by_step_id[outcome.step_id] = det_result_id
                if outcome.task_id and outcome.task_id not in task_result_id_by_task_id:
                    task_result_id_by_task_id[outcome.task_id] = det_result_id

                normalized_results.append(
                    NormalizedStepResult(
                        result_id=det_result_id,
                        test_run_id=test_run_id,
                        task_id=task_fk,
                        execution_id=exec_fk,
                        raw_task_id=outcome.task_id,
                        workflow_id=wf_id_str,
                        step_id=outcome.step_id,
                        step_order=outcome.step_order,
                        engine_type=engine_type,
                        execution_status=engine_res.status,
                        test_name=outcome.test_name[:150],
                        status=outcome.status.value,
                        started_at=s_at,
                        completed_at=c_at,
                        duration_ms=duration_ms,
                        executed_at=ex_at,
                        error_category=err_cat,
                        error_message=sanitized_err,
                        expected_value=sanitized_expected,
                        actual_value=actual_payload,
                        evidence_ids=ev_ids,
                    )
                )

            # Record synthetic engine-level TestResult if the engine failed/errored without step failure coverage
            if engine_res.status == ExecutionStatus.FAILED and (not engine_res.step_outcomes or (engine_res.error_message and not has_failure_outcome)):
                sanitized_engine_err = (
                    sanitize_text_secrets(engine_res.error_message, extra_secrets=secret_list)
                    if engine_res.error_message
                    else f"{engine_type.value} engine execution failed."
                )
                engine_err_cat = _classify_error_category(
                    status="error",
                    error_message=sanitized_engine_err,
                    error_code=str((engine_res.metadata or {}).get("error_code") or ""),
                )
                engine_dur_ms = _compute_duration_ms(None, engine_started, engine_completed)
                engine_ex_at = engine_completed or engine_started or datetime.now(timezone.utc)
                engine_seed = f"{test_run_id}|{engine_type.value}|engine_failure|{engine_ex_at.isoformat()}|{sanitized_engine_err[:80]}"
                engine_res_id = uuid.uuid5(_RESULT_UUID_NS, engine_seed)
                normalized_results.append(
                    NormalizedStepResult(
                        result_id=engine_res_id,
                        test_run_id=test_run_id,
                        task_id=None,
                        execution_id=None,
                        raw_task_id=None,
                        workflow_id=None,
                        step_id=None,
                        step_order=None,
                        engine_type=engine_type,
                        execution_status=engine_res.status,
                        test_name=f"{engine_type.value}:engine_execution",
                        status="error",
                        started_at=engine_started,
                        completed_at=engine_completed,
                        duration_ms=engine_dur_ms,
                        executed_at=engine_ex_at,
                        error_category=engine_err_cat,
                        error_message=sanitized_engine_err,
                        expected_value={"execution_status": "completed"},
                        actual_value={
                            "engine_type": engine_type.value,
                            "execution_status": engine_res.status.value,
                            "started_at": engine_started.isoformat() if engine_started else None,
                            "completed_at": engine_completed.isoformat() if engine_completed else None,
                            "duration_ms": engine_dur_ms,
                            "error_category": engine_err_cat,
                            "engine_metadata": engine_ctx,
                            "evidence_ids": [str(ev.evidence_id) for ev in engine_res.evidence],
                        },
                        evidence_ids=[str(ev.evidence_id) for ev in engine_res.evidence],
                    )
                )

            # Normalize measured metrics (preserving intervals & engine metadata; never fabricating missing metrics)
            for m_idx, sample in enumerate(engine_res.metrics):
                rec_at = _ensure_utc(sample.recorded_at) or engine_completed or datetime.now(timezone.utc)
                canonical = _CANONICAL_METRIC_NAMES.get(sample.metric_name.strip().lower(), sample.metric_name.strip().lower())
                sanitized_labels = sanitize_evidence_metadata(dict(sample.labels or {}), extra_secrets=secret_list)
                enriched_labels: Dict[str, Any] = {
                    **sanitized_labels,
                    "engine_type": engine_type.value,
                    "canonical_metric": canonical,
                }
                if engine_started is not None:
                    enriched_labels["interval_started_at"] = engine_started.isoformat()
                if engine_completed is not None:
                    enriched_labels["interval_ended_at"] = engine_completed.isoformat()
                if interval_seconds is not None:
                    enriched_labels["measurement_interval_seconds"] = interval_seconds
                if engine_ctx:
                    for key in ("requested_virtual_users", "actual_spawned_virtual_users", "browser_type"):
                        if key in engine_ctx and key not in enriched_labels:
                            enriched_labels[key] = engine_ctx[key]

                label_key = json.dumps(sanitized_labels, sort_keys=True, default=str)
                metric_seed = f"{test_run_id}|{engine_type.value}|{m_idx}|{sample.metric_name}|{label_key}|{rec_at.isoformat()}"
                det_metric_id = uuid.uuid5(_METRIC_UUID_NS, metric_seed)
                normalized_metrics.append(
                    NormalizedMetricRecord(
                        metric_id=det_metric_id,
                        test_run_id=test_run_id,
                        engine_type=engine_type,
                        metric_name=sample.metric_name[:100],
                        canonical_metric_name=canonical,
                        metric_value=float(sample.metric_value),
                        unit=sample.unit[:30],
                        labels=enriched_labels,
                        recorded_at=rec_at,
                    )
                )

        return NormalizedExecutionBundle(
            test_run_id=test_run_id,
            overall_status=overall_status,
            engines=list(engine_results.keys()),
            results=normalized_results,
            metrics=normalized_metrics,
            step_result_id_by_step_id=step_result_id_by_step_id,
            task_result_id_by_task_id=task_result_id_by_task_id,
        )

    @staticmethod
    def process_execution_result(
        db: Session,
        *,
        execution_result: ExecutionResult,
        evidence_store: Optional[EvidenceStore] = None,
        execution_request: Optional[ExecutionRequest] = None,
        task_id_map: Optional[Dict[str, uuid.UUID]] = None,
        execution_id_map: Optional[Dict[str, uuid.UUID]] = None,
        current_user: Optional[User] = None,
        on_duplicate: Literal["ignore", "raise"] = "ignore",
        update_run_status: bool = True,
        allow_cancelled_evidence: bool = False,
        strict_task_references: bool = False,
        strict_workflow_references: bool = False,
        extra_secrets: Optional[Iterable[str]] = None,
    ) -> ResultProcessingReport:
        """Normalize and atomically persist TestResults, PerformanceMetrics, and Evidence associations."""
        return ResultProcessingService._process_engines(
            db,
            test_run_id=execution_result.test_run_id,
            overall_status=execution_result.overall_status,
            completed_at=execution_result.completed_at,
            engine_results=execution_result.engine_results,
            evidence_store=evidence_store,
            execution_request=execution_request,
            task_id_map=task_id_map,
            execution_id_map=execution_id_map,
            current_user=current_user,
            on_duplicate=on_duplicate,
            update_run_status=update_run_status,
            allow_cancelled_evidence=allow_cancelled_evidence,
            strict_task_references=strict_task_references,
            strict_workflow_references=strict_workflow_references,
            extra_secrets=extra_secrets,
        )

    @staticmethod
    def process_engine_result(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        engine_result: EngineExecutionResult,
        evidence_store: Optional[EvidenceStore] = None,
        execution_request: Optional[ExecutionRequest] = None,
        task_id_map: Optional[Dict[str, uuid.UUID]] = None,
        execution_id_map: Optional[Dict[str, uuid.UUID]] = None,
        current_user: Optional[User] = None,
        on_duplicate: Literal["ignore", "raise"] = "ignore",
        update_run_status: bool = True,
        allow_cancelled_evidence: bool = False,
        strict_task_references: bool = False,
        strict_workflow_references: bool = False,
        extra_secrets: Optional[Iterable[str]] = None,
    ) -> ResultProcessingReport:
        """Normalize and atomically persist a single EngineExecutionResult."""
        return ResultProcessingService._process_engines(
            db,
            test_run_id=test_run_id,
            overall_status=engine_result.status,
            completed_at=engine_result.completed_at or datetime.now(timezone.utc),
            engine_results={engine_result.engine_type: engine_result},
            evidence_store=evidence_store,
            execution_request=execution_request,
            task_id_map=task_id_map,
            execution_id_map=execution_id_map,
            current_user=current_user,
            on_duplicate=on_duplicate,
            update_run_status=update_run_status,
            allow_cancelled_evidence=allow_cancelled_evidence,
            strict_task_references=strict_task_references,
            strict_workflow_references=strict_workflow_references,
            extra_secrets=extra_secrets,
        )

    @staticmethod
    def _process_engines(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        overall_status: ExecutionStatus,
        completed_at: Optional[datetime],
        engine_results: Dict[EngineType, EngineExecutionResult],
        evidence_store: Optional[EvidenceStore],
        execution_request: Optional[ExecutionRequest],
        task_id_map: Optional[Dict[str, uuid.UUID]],
        execution_id_map: Optional[Dict[str, uuid.UUID]],
        current_user: Optional[User],
        on_duplicate: Literal["ignore", "raise"],
        update_run_status: bool,
        allow_cancelled_evidence: bool,
        strict_task_references: bool,
        strict_workflow_references: bool,
        extra_secrets: Optional[Iterable[str]],
    ) -> ResultProcessingReport:
        run, wf_by_task = ResultProcessingService._validate_run_and_references(
            db,
            test_run_id=test_run_id,
            overall_status=overall_status,
            engine_results=engine_results,
            execution_request=execution_request,
            task_id_map=task_id_map,
            execution_id_map=execution_id_map,
            current_user=current_user,
            strict_task_references=strict_task_references,
            strict_workflow_references=strict_workflow_references,
        )

        # Ensure EvidenceStore is supplied if any active/non-cancelled evidence needs persistence
        has_any_evidence = any(
            bool(er.evidence) or any(bool(so.evidence) for so in er.step_outcomes)
            for er in engine_results.values()
            if er.status != ExecutionStatus.CANCELLED or allow_cancelled_evidence
        )
        if has_any_evidence and evidence_store is None:
            raise ValidationDomainError(
                code="EVIDENCE_STORE_REQUIRED",
                message="EvidenceStore is required when persisting execution results that contain evidence references.",
            )

        bundle = ResultProcessingService.normalize_execution(
            db,
            test_run_id=test_run_id,
            overall_status=overall_status,
            engine_results=engine_results,
            execution_request=execution_request,
            workflow_by_task=wf_by_task,
            task_id_map=task_id_map,
            execution_id_map=execution_id_map,
            extra_secrets=extra_secrets,
        )

        saved_results: List[TestResult] = []
        persisted_res_cnt = 0
        reused_res_cnt = 0
        saved_metrics: List[PerformanceMetric] = []
        persisted_met_cnt = 0
        reused_met_cnt = 0
        saved_evidence: List[EvidenceOut] = []
        persisted_ev_cnt = 0
        reused_ev_cnt = 0

        try:
            # 1. Persist TestResults (within uncommitted transaction)
            for item in bundle.results:
                existing_res = TestResultRepository.get_by_id(db, item.result_id)
                if existing_res is not None:
                    if existing_res.test_run_id != test_run_id:
                        raise ConflictError(
                            code="RESULT_ID_CONFLICT",
                            message="Result ID conflicts with an existing record from another test run.",
                        )
                    if on_duplicate == "raise":
                        raise ConflictError(
                            code="DUPLICATE_RESULT_PROCESSING",
                            message="Execution results have already been processed for this test run.",
                        )
                    saved_results.append(existing_res)
                    reused_res_cnt += 1
                    continue

                created_res = TestResultRepository.create(
                    db,
                    result_id=item.result_id,
                    test_run_id=test_run_id,
                    task_id=item.task_id,
                    execution_id=item.execution_id,
                    test_name=item.test_name,
                    status=item.status,
                    error_message=item.error_message,
                    expected_value=item.expected_value,
                    actual_value=item.actual_value,
                    executed_at=item.executed_at,
                )
                saved_results.append(created_res)
                persisted_res_cnt += 1

            # 2. Persist PerformanceMetrics (within uncommitted transaction)
            for m in bundle.metrics:
                existing_met = PerformanceMetricRepository.get_by_id(db, m.metric_id)
                if existing_met is not None:
                    if existing_met.test_run_id != test_run_id:
                        raise ConflictError(
                            code="METRIC_ID_CONFLICT",
                            message="Metric ID conflicts with an existing record from another test run.",
                        )
                    if on_duplicate == "raise":
                        raise ConflictError(
                            code="DUPLICATE_RESULT_PROCESSING",
                            message="Execution metrics have already been processed for this test run.",
                        )
                    saved_metrics.append(existing_met)
                    reused_met_cnt += 1
                    continue

                created_met = PerformanceMetricRepository.create(
                    db,
                    metric_id=m.metric_id,
                    test_run_id=test_run_id,
                    metric_name=m.metric_name,
                    metric_value=m.metric_value,
                    unit=m.unit,
                    labels=m.labels,
                    recorded_at=m.recorded_at,
                )
                saved_metrics.append(created_met)
                persisted_met_cnt += 1

            # 3. Persist Evidence associations without separate commit (atomic rollback if verification fails)
            if evidence_store is not None:
                before_ev_ids = {
                    rec.evidence_id for rec in EvidenceRepository.list_all_by_run(db, test_run_id)
                }
                for engine_res in engine_results.values():
                    has_ev = bool(engine_res.evidence) or any(bool(o.evidence) for o in engine_res.step_outcomes)
                    if not has_ev and engine_res.status != ExecutionStatus.CANCELLED:
                        continue
                    if engine_res.status == ExecutionStatus.CANCELLED and not allow_cancelled_evidence:
                        continue
                    ev_list = EvidenceService.persist_engine_result(
                        db,
                        test_run_id=test_run_id,
                        engine_result=engine_res,
                        evidence_store=evidence_store,
                        execution_request=execution_request,
                        result_id_by_step_id=bundle.step_result_id_by_step_id,
                        result_id_by_task_id=bundle.task_result_id_by_task_id,
                        current_user=current_user,
                        on_duplicate=on_duplicate,
                        allow_cancelled=allow_cancelled_evidence,
                        auto_commit=False,
                        extra_secrets=extra_secrets,
                    )
                    for ev_out in ev_list:
                        saved_evidence.append(ev_out)
                        if ev_out.evidence_id in before_ev_ids:
                            reused_ev_cnt += 1
                        else:
                            persisted_ev_cnt += 1
                            before_ev_ids.add(ev_out.evidence_id)

            # 4. Update active TestRun terminal status cleanly without violating ck_test_runs_status
            if update_run_status and run.status in {"queued", "running"}:
                status_map = {
                    ExecutionStatus.COMPLETED: "completed",
                    ExecutionStatus.PARTIAL: "completed",
                    ExecutionStatus.FAILED: "failed",
                    ExecutionStatus.CANCELLED: "cancelled",
                }
                target_status = status_map.get(overall_status, "failed")
                run.status = target_status
                fin_at = _ensure_utc(completed_at) or datetime.now(timezone.utc)
                if run.started_at is not None:
                    started_utc = _ensure_utc(run.started_at)
                    if started_utc and fin_at < started_utc:
                        fin_at = started_utc
                if run.completed_at is None:
                    run.completed_at = fin_at

            db.commit()
            for r in saved_results:
                db.refresh(r)
            for m in saved_metrics:
                db.refresh(m)
            db.refresh(run)

            log_audit_event(
                "RESULT_PROCESSING",
                actor_id=str(current_user.user_id) if current_user else "system",
                resource_type="test_run",
                resource_id=str(test_run_id),
                metadata={
                    "overall_status": overall_status.value,
                    "run_status": run.status,
                    "persisted_results": persisted_res_cnt,
                    "persisted_metrics": persisted_met_cnt,
                    "persisted_evidence": persisted_ev_cnt,
                },
            )

            return ResultProcessingReport(
                test_run_id=test_run_id,
                overall_status=overall_status,
                run_status=run.status,
                engines_processed=bundle.engines,
                test_results=[TestResultOut.model_validate(r) for r in saved_results],
                performance_metrics=[PerformanceMetricOut.model_validate(m) for m in saved_metrics],
                evidence=saved_evidence,
                persisted_results_count=persisted_res_cnt,
                reused_results_count=reused_res_cnt,
                persisted_metrics_count=persisted_met_cnt,
                reused_metrics_count=reused_met_cnt,
                persisted_evidence_count=persisted_ev_cnt,
                reused_evidence_count=reused_ev_cnt,
            )

        except AppError:
            _safe_rollback(db)
            raise
        except IntegrityError as exc:
            _safe_rollback(db)
            logger.warning(
                "result_processing_integrity_conflict",
                test_run_id=str(test_run_id),
                error_type=type(exc).__name__,
            )
            raise ConflictError(
                code="RESULT_PROCESSING_DB_CONFLICT",
                message="Execution result persistence violated a database constraint.",
            ) from exc
        except (OperationalError, InterfaceError) as exc:
            _safe_rollback(db)
            logger.error(
                "result_processing_db_unavailable",
                test_run_id=str(test_run_id),
                error_type=type(exc).__name__,
            )
            raise ServiceUnavailableError(
                code="DATABASE_UNAVAILABLE",
                message="Database is unavailable; execution results could not be persisted.",
            ) from exc
        except SQLAlchemyError as exc:
            _safe_rollback(db)
            logger.error(
                "result_processing_failed",
                test_run_id=str(test_run_id),
                error_type=type(exc).__name__,
            )
            raise AppError(
                code="RESULT_PROCESSING_FAILED",
                message="Database transaction failed during execution result processing.",
                status_code=500,
            ) from exc
