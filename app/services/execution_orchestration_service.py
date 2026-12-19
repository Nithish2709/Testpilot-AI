"""Execution orchestration service connecting ExecutionManager with ResultProcessingService (Phase 4.2)."""

import concurrent.futures
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence
import uuid
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from app.core.cache import get_cache_backend
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.core.logging import correlation_id_ctx, get_logger
from app.core.middleware import log_audit_event
from app.execution.contracts import (
    EngineTaskSpec,
    EngineType,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
)
from app.execution.evidence_store import EvidenceStore
from app.execution.exceptions import (
    EngineExecutionFailedError,
    EngineUnavailableError,
    ExecutionCancelledError,
    ExecutionError,
    InvalidExecutionConfigError,
    UnknownEngineError,
)
from app.execution.manager import ExecutionManager
from app.models import (
    Application,
    Project,
    SimulationTask,
    TestRun,
    User,
    Workflow,
    WorkflowExecution,
)
from app.repositories.domain import TestRunRepository
from app.services.evidence_service import sanitize_text_secrets
from app.services.platform_service import TestRunService, ensure_writer
from app.services.result_processing_service import (
    ResultProcessingReport,
    ResultProcessingService,
)

logger = get_logger("execution_orchestration")

_LOCK_PREFIX = "lock:test_run_exec:"
_TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled"}


@dataclass(frozen=True)
class OrchestrationOutcome:
    """Unified FastAPI-independent outcome returned after orchestrated execution and persistence."""

    test_run_id: uuid.UUID
    execution_id: str
    correlation_id: str
    final_status: ExecutionStatus
    run_status: str
    engines_used: List[EngineType]
    started_at: datetime
    completed_at: datetime
    duration_ms: float
    error_category: Optional[str]
    error_message: Optional[str]
    execution_result: Optional[ExecutionResult]
    processing_report: Optional[ResultProcessingReport]


@dataclass(frozen=True)
class CancellationOutcome:
    """Result of requesting cancellation through the orchestration layer."""

    test_run_id: uuid.UUID
    correlation_id: str
    run_status: str
    engine_cancel_results: Dict[EngineType, bool]
    already_cancelled: bool = False
    signal_redis_backed: bool = False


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


def _derive_error_category(exc: BaseException) -> str:
    if isinstance(exc, EngineExecutionFailedError):
        if exc.error_code == "EXECUTION_TIMEOUT_CLEANUP_PENDING":
            return "timeout_cleanup_pending"
        if exc.error_code == "EXECUTION_TIMEOUT":
            return "timeout"
    if isinstance(exc, ExecutionCancelledError):
        return "cancelled"
    if isinstance(exc, EngineUnavailableError):
        return "engine_unavailable"
    if isinstance(exc, UnknownEngineError):
        return "unknown_engine"
    if isinstance(exc, InvalidExecutionConfigError):
        return "invalid_config"
    if isinstance(exc, ServiceUnavailableError):
        return "database_unavailable"
    if isinstance(exc, ValidationDomainError):
        return "validation_error"
    if isinstance(exc, ConflictError):
        return "state_conflict"
    if isinstance(exc, ExecutionError):
        return "engine_failure"
    if isinstance(exc, SQLAlchemyError):
        return "database_error"
    return "orchestration_error"


class ExecutionOrchestrationService:
    """
    Coordinates the end-to-end execution lifecycle without coupling to FastAPI or Celery:

    TestRun Validation -> Snapshot Request Build -> ExecutionManager Execution ->
    Cancellation/Stale Check -> ResultProcessingService Persistence -> OrchestrationOutcome.
    """

    def __init__(
        self,
        execution_manager: ExecutionManager,
        *,
        cancel_poll_interval_seconds: float = 0.5,
    ) -> None:
        self._execution_manager = execution_manager
        self._cancel_poll_interval_seconds = max(0.05, float(cancel_poll_interval_seconds))
        self._state_lock = threading.Lock()
        self._lingering_futures: Dict[uuid.UUID, concurrent.futures.Future] = {}

    def _start_cancellation_watcher(
        self,
        *,
        cache: Any,
        test_run_id: uuid.UUID,
        execution_id: str,
        required_engines: List[EngineType],
        stop_event: threading.Event,
    ) -> threading.Thread:
        """
        Start a bounded-interval daemon thread observing shared cancellation signals.

        Forwards cancellation directly to the local ExecutionManager so active Locust/Playwright
        subprocesses terminate within their bounded grace period.
        """
        run_id_str = str(test_run_id)
        interval = self._cancel_poll_interval_seconds

        def _watch() -> None:
            while not stop_event.wait(timeout=interval):
                try:
                    if cache.is_cancellation_requested(run_id_str, execution_id=execution_id):
                        logger.info(
                            "orchestration_remote_cancel_observed",
                            test_run_id=run_id_str,
                            execution_id=execution_id,
                            engines=[e.value for e in required_engines],
                        )
                        self._execution_manager.cancel(test_run_id, engine_types=required_engines)
                        return
                except Exception as exc:
                    logger.warning(
                        "orchestration_cancel_watch_error",
                        test_run_id=run_id_str,
                        error_type=type(exc).__name__,
                    )

        thread = threading.Thread(
            target=_watch,
            name=f"cancel-watch-{run_id_str[:8]}",
            daemon=True,
        )
        thread.start()
        return thread

    @property
    def execution_manager(self) -> ExecutionManager:
        return self._execution_manager

    def active_timed_out_run_ids(self) -> List[uuid.UUID]:
        """Return test_run_ids whose timed-out execution thread has not yet exited."""
        with self._state_lock:
            return [rid for rid, fut in self._lingering_futures.items() if not fut.done()]

    @staticmethod
    def _await_future_cleanup(future: concurrent.futures.Future, grace_seconds: float) -> bool:
        """Wait a bounded grace period for a cancelled engine execution thread to exit cleanly."""
        if future.done():
            return True
        if grace_seconds <= 0:
            return False
        try:
            future.result(timeout=float(grace_seconds))
            return True
        except concurrent.futures.TimeoutError:
            return future.done()
        except Exception:
            # Engine exited with an exception after cancellation was requested
            return True

    def _track_lingering_timeout_future(
        self,
        *,
        test_run_id: uuid.UUID,
        execution_id: str,
        future: concurrent.futures.Future,
        lock_key: str,
        lock_token: Optional[str],
    ) -> None:
        """Track a timed-out execution thread until it exits and release its dispatch lock then."""
        with self._state_lock:
            self._lingering_futures[test_run_id] = future

        def _on_done(_fut: concurrent.futures.Future) -> None:
            with self._state_lock:
                if self._lingering_futures.get(test_run_id) is _fut:
                    self._lingering_futures.pop(test_run_id, None)
            if lock_token is not None:
                get_cache_backend().release_lock(lock_key, lock_token)
            logger.info(
                "orchestration_timed_out_worker_exited",
                test_run_id=str(test_run_id),
                execution_id=execution_id,
            )

        future.add_done_callback(_on_done)

    @staticmethod
    def _load_authorized_run(
        db: Session,
        test_run_id: uuid.UUID,
        current_user: Optional[User],
        *,
        require_writer: bool = True,
    ) -> TestRun:
        if current_user is not None:
            if require_writer:
                ensure_writer(current_user)
            return TestRunService.get_run_or_403(db, test_run_id, current_user)
        run = TestRunRepository.get_by_id(db, test_run_id)
        if not run:
            raise NotFoundError(code="TEST_RUN_NOT_FOUND", message="The requested test run does not exist.")
        return run

    @staticmethod
    def _resolve_target_url(
        db: Session,
        run: TestRun,
        explicit_target_url: Optional[str],
    ) -> str:
        if explicit_target_url and explicit_target_url.strip():
            return explicit_target_url.strip()
        project = db.get(Project, run.project_id)
        if project is not None and project.application_id is not None:
            app = db.get(Application, project.application_id)
            if app is not None and app.application_url:
                return app.application_url
        raise ValidationDomainError(
            code="MISSING_TARGET_URL",
            message="No target application URL is configured for this test run's project.",
        )

    @staticmethod
    def _build_tasks_from_simulation_tasks(
        db: Session,
        run: TestRun,
    ) -> tuple[List[EngineTaskSpec], Dict[str, uuid.UUID]]:
        stmt = (
            select(SimulationTask)
            .where(SimulationTask.test_run_id == run.test_run_id)
            .order_by(SimulationTask.created_at.asc(), SimulationTask.task_id.asc())
        )
        sim_tasks = list(db.execute(stmt).scalars().all())
        if not sim_tasks:
            raise ValidationDomainError(
                code="NO_SIMULATION_TASKS",
                message="Test run has no associated simulation tasks or explicit execution tasks.",
            )

        specs: List[EngineTaskSpec] = []
        task_id_map: Dict[str, uuid.UUID] = {}
        for st in sim_tasks:
            snap = copy.deepcopy(st.workflow_snapshot or {})
            steps = snap.get("steps") or []
            if not steps:
                raise ValidationDomainError(
                    code="INVALID_TASK_SNAPSHOT",
                    message="Simulation task workflow_snapshot must define at least one step.",
                )
            try:
                engine_type = EngineType(st.execution_engine)
                spec = EngineTaskSpec(
                    task_id=str(st.task_id),
                    workflow_id=st.workflow_id,
                    version_id=uuid.UUID(str(snap["version_id"])) if snap.get("version_id") else None,
                    persona_id=st.persona_id,
                    persona_name=snap.get("persona_name"),
                    engine_type=engine_type,
                    virtual_users=int(snap.get("virtual_users", 1)),
                    steps=steps,
                    execution_parameters=dict(snap.get("execution_parameters") or {}),
                )
            except (ValueError, TypeError, ValidationError) as exc:
                raise ValidationDomainError(
                    code="INVALID_TASK_SNAPSHOT",
                    message="Failed to build EngineTaskSpec from persisted simulation task snapshot.",
                ) from exc
            specs.append(spec)
            task_id_map[str(st.task_id)] = st.task_id
        return specs, task_id_map

    @staticmethod
    def _validate_explicit_task_associations(
        db: Session,
        run: TestRun,
        tasks: Sequence[EngineTaskSpec],
        task_id_map: Dict[str, uuid.UUID],
        execution_id_map: Dict[str, uuid.UUID],
    ) -> None:
        if not tasks:
            raise ValidationDomainError(
                code="NO_EXECUTION_TASKS",
                message="Execution request must contain at least one task.",
            )
        for task in tasks:
            wf = db.get(Workflow, task.workflow_id)
            if wf is not None and wf.project_id != run.project_id:
                raise ValidationDomainError(
                    code="INVALID_WORKFLOW_ASSOCIATION",
                    message="Task workflow belongs to a different project than the target test run.",
                )
            try:
                parsed_tid = uuid.UUID(str(task.task_id))
            except (ValueError, TypeError):
                parsed_tid = None
            if parsed_tid is not None:
                sim_task = db.get(SimulationTask, parsed_tid)
                if sim_task is not None and sim_task.test_run_id != run.test_run_id:
                    raise ValidationDomainError(
                        code="INVALID_TASK_ASSOCIATION",
                        message="Task references a SimulationTask belonging to a different test run.",
                    )

        for sim_task_uuid in task_id_map.values():
            sim_task = db.get(SimulationTask, sim_task_uuid)
            if sim_task is None or sim_task.test_run_id != run.test_run_id:
                raise ValidationDomainError(
                    code="INVALID_TASK_ASSOCIATION",
                    message="Mapped SimulationTask does not exist or belongs to a different test run.",
                )

        for exec_uuid in execution_id_map.values():
            wf_exec = db.get(WorkflowExecution, exec_uuid)
            if wf_exec is None or wf_exec.test_run_id != run.test_run_id:
                raise ValidationDomainError(
                    code="INVALID_WORKFLOW_EXECUTION_ASSOCIATION",
                    message="Mapped WorkflowExecution does not exist or belongs to a different test run.",
                )

    @staticmethod
    def build_execution_request(
        db: Session,
        *,
        run: TestRun,
        target_base_url: Optional[str] = None,
        tasks: Optional[List[EngineTaskSpec]] = None,
        task_id_map: Optional[Dict[str, uuid.UUID]] = None,
        execution_id_map: Optional[Dict[str, uuid.UUID]] = None,
        fail_fast: bool = False,
    ) -> tuple[ExecutionRequest, Dict[str, uuid.UUID], Dict[str, uuid.UUID]]:
        """Build a validated ExecutionRequest from persisted immutable TestRun & task snapshots."""
        resolved_url = ExecutionOrchestrationService._resolve_target_url(db, run, target_base_url)
        resolved_task_map = dict(task_id_map or {})
        resolved_exec_map = dict(execution_id_map or {})

        if tasks is not None:
            resolved_tasks = list(tasks)
            ExecutionOrchestrationService._validate_explicit_task_associations(
                db, run, resolved_tasks, resolved_task_map, resolved_exec_map
            )
        else:
            resolved_tasks, loaded_map = ExecutionOrchestrationService._build_tasks_from_simulation_tasks(db, run)
            resolved_task_map.update(loaded_map)
            ExecutionOrchestrationService._validate_explicit_task_associations(
                db, run, resolved_tasks, resolved_task_map, resolved_exec_map
            )

        frozen_snapshot = copy.deepcopy(run.configuration_snapshot or {})
        try:
            request = ExecutionRequest(
                test_run_id=run.test_run_id,
                project_id=run.project_id,
                target_base_url=resolved_url,
                configuration_snapshot=frozen_snapshot,
                tasks=resolved_tasks,
                fail_fast=fail_fast,
            )
        except ValidationError as exc:
            raise ValidationDomainError(
                code="INVALID_EXECUTION_REQUEST",
                message="Execution request failed validation against persisted run configuration.",
            ) from exc

        return request, resolved_task_map, resolved_exec_map

    @staticmethod
    def _mark_run_failed_if_active(db: Session, test_run_id: uuid.UUID, completed_at: datetime) -> None:
        """Atomically mark run 'failed' ONLY if still queued/running (never overwrite 'cancelled'/'completed')."""
        try:
            _safe_rollback(db)
            fin = _ensure_utc(completed_at) or datetime.now(timezone.utc)
            stmt = (
                update(TestRun)
                .where(
                    TestRun.test_run_id == test_run_id,
                    TestRun.status.in_(("queued", "running")),
                )
                .values(status="failed", completed_at=fin)
            )
            result = db.execute(stmt)
            if result.rowcount:
                fresh = TestRunRepository.get_by_id(db, test_run_id)
                if fresh is not None and fresh.started_at is None:
                    fresh.started_at = fin
                elif fresh is not None and fresh.started_at is not None:
                    started_utc = _ensure_utc(fresh.started_at)
                    if started_utc and fin < started_utc:
                        fresh.completed_at = started_utc
            db.commit()
        except Exception:
            _safe_rollback(db)

    def orchestrate_test_run(
        self,
        db: Session,
        *,
        test_run_id: uuid.UUID,
        current_user: Optional[User] = None,
        target_base_url: Optional[str] = None,
        tasks: Optional[List[EngineTaskSpec]] = None,
        task_id_map: Optional[Dict[str, uuid.UUID]] = None,
        execution_id_map: Optional[Dict[str, uuid.UUID]] = None,
        evidence_store: Optional[EvidenceStore] = None,
        fail_fast: bool = False,
        execution_timeout_seconds: Optional[float] = None,
        timeout_cleanup_grace_seconds: float = 5.0,
        on_duplicate: Literal["ignore", "raise"] = "ignore",
        allow_cancelled_evidence: bool = False,
        strict_task_references: bool = False,
        strict_workflow_references: bool = False,
        extra_secrets: Optional[Iterable[str]] = None,
        correlation_id: Optional[str] = None,
    ) -> OrchestrationOutcome:
        """
        Execute a queued TestRun end-to-end through ExecutionManager and ResultProcessingService.

        Never marks a TestRun 'completed' before result persistence succeeds, never overwrites a
        'cancelled' run with a stale result, and prevents duplicate concurrent dispatch.
        """
        execution_id = str(uuid.uuid4())
        effective_corr_id = correlation_id or correlation_id_ctx.get("-")
        if effective_corr_id == "-":
            effective_corr_id = execution_id
        corr_token = correlation_id_ctx.set(effective_corr_id)

        secret_list = [str(s) for s in (extra_secrets or ()) if s]
        lock_key = f"{_LOCK_PREFIX}{test_run_id}"
        lock_ttl = int(max(60.0, (execution_timeout_seconds or 300.0) + 60.0))
        cache = get_cache_backend()
        lock_token: Optional[str] = None
        started_at = datetime.now(timezone.utc)
        required_engines: List[EngineType] = []

        try:
            # 1. Load & authorize TestRun
            run = self._load_authorized_run(db, test_run_id, current_user, require_writer=True)

            # 2. Enforce valid starting state before acquiring lock / mutating DB
            if run.status == "running":
                raise ConflictError(
                    code="TEST_RUN_ALREADY_RUNNING",
                    message="Test run is already running.",
                )
            if run.status in _TERMINAL_RUN_STATUSES:
                raise ConflictError(
                    code="INVALID_RUN_STATE",
                    message=f"Cannot execute a test run in terminal state '{run.status}'.",
                )

            # 3. Acquire exclusive per-run dispatch lock
            lock_token = cache.acquire_lock(lock_key, ttl_seconds=lock_ttl)
            if lock_token is None:
                raise ConflictError(
                    code="TEST_RUN_ALREADY_RUNNING",
                    message="Duplicate execution dispatch rejected: test run is already active.",
                )

            # 4. Build and validate ExecutionRequest from persisted snapshots
            request, resolved_task_map, resolved_exec_map = self.build_execution_request(
                db,
                run=run,
                target_base_url=target_base_url,
                tasks=tasks,
                task_id_map=task_id_map,
                execution_id_map=execution_id_map,
                fail_fast=fail_fast,
            )

            # 5. Preflight engine availability and config validation
            required_engines = self._execution_manager.validate_request(request)

            # 6. Atomic conditional transition: queued -> running (cross-process safe even if lock expires)
            transition_res = db.execute(
                update(TestRun)
                .where(TestRun.test_run_id == test_run_id, TestRun.status == "queued")
                .values(status="running", started_at=started_at)
            )
            db.commit()
            if not transition_res.rowcount:
                db.expire_all()
                fresh = TestRunRepository.get_by_id(db, test_run_id)
                if fresh is not None and fresh.status == "cancelled":
                    raise ConflictError(
                        code="TEST_RUN_CANCELLED",
                        message="Test run was cancelled before execution started.",
                    )
                if fresh is not None and fresh.status == "running":
                    raise ConflictError(
                        code="TEST_RUN_ALREADY_RUNNING",
                        message="Test run is already running in another worker.",
                    )
                state_label = fresh.status if fresh is not None else "missing"
                raise ConflictError(
                    code="INVALID_RUN_STATE",
                    message=f"Cannot start execution for test run in state '{state_label}'.",
                )
            db.refresh(run)

            logger.info(
                "orchestration_started",
                test_run_id=str(test_run_id),
                execution_id=execution_id,
                engines=[e.value for e in required_engines],
                task_count=len(request.tasks),
            )

            # 7. Execute engines with cross-process cancellation watcher + optional bounded timeout
            cancel_stop_event = threading.Event()
            cancel_watcher = self._start_cancellation_watcher(
                cache=cache,
                test_run_id=test_run_id,
                execution_id=execution_id,
                required_engines=required_engines,
                stop_event=cancel_stop_event,
            )
            try:
                if execution_timeout_seconds is not None and execution_timeout_seconds > 0:
                    grace_seconds = max(0.0, float(timeout_cleanup_grace_seconds))
                    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
                    future = pool.submit(self._execution_manager.execute, request)
                    try:
                        exec_result = future.result(timeout=float(execution_timeout_seconds))
                    except concurrent.futures.TimeoutError as exc:
                        cancel_results = self._execution_manager.cancel(test_run_id, engine_types=required_engines)
                        logger.warning(
                            "orchestration_timeout_cancel_requested",
                            test_run_id=str(test_run_id),
                            execution_id=execution_id,
                            timeout_seconds=float(execution_timeout_seconds),
                            cleanup_grace_seconds=grace_seconds,
                            cancel_results={k.value: v for k, v in cancel_results.items()},
                        )
                        worker_cleaned_up = self._await_future_cleanup(future, grace_seconds)
                        if not worker_cleaned_up:
                            self._track_lingering_timeout_future(
                                test_run_id=test_run_id,
                                execution_id=execution_id,
                                future=future,
                                lock_key=lock_key,
                                lock_token=lock_token,
                            )
                            lock_token = None  # Released when lingering thread exits
                            pool.shutdown(wait=False, cancel_futures=True)
                            log_audit_event(
                                "TEST_RUN_TIMEOUT_CLEANUP_PENDING",
                                actor_id=str(current_user.user_id) if current_user else "system",
                                resource_type="test_run",
                                resource_id=str(test_run_id),
                                outcome="partial",
                                metadata={
                                    "execution_id": execution_id,
                                    "timeout_seconds": float(execution_timeout_seconds),
                                    "worker_cleaned_up": False,
                                },
                            )
                            raise EngineExecutionFailedError(
                                f"Execution orchestration exceeded timeout of {execution_timeout_seconds}s; "
                                f"worker did not terminate within {grace_seconds}s cleanup grace period.",
                                error_code="EXECUTION_TIMEOUT_CLEANUP_PENDING",
                            ) from exc

                        pool.shutdown(wait=False)
                        raise EngineExecutionFailedError(
                            f"Execution orchestration exceeded timeout of {execution_timeout_seconds}s.",
                            error_code="EXECUTION_TIMEOUT",
                        ) from exc
                    else:
                        pool.shutdown(wait=False)
                else:
                    exec_result = self._execution_manager.execute(request)
            finally:
                cancel_stop_event.set()
                cancel_watcher.join(timeout=1.0)
                if lock_token is not None:
                    # Only clear cancellation signal scoped to this execution_id when no lingering worker remains
                    cache.clear_cancellation_signal(str(test_run_id), execution_id=execution_id)

            # 8. Stale-result check: never overwrite a run cancelled by another process while engines executed
            db.expire_all()
            db.refresh(run)
            if run.status == "cancelled" and exec_result.overall_status != ExecutionStatus.CANCELLED:
                logger.warning(
                    "orchestration_stale_result_discarded",
                    test_run_id=str(test_run_id),
                    execution_id=execution_id,
                    discarded_status=exec_result.overall_status.value,
                )
                log_audit_event(
                    "TEST_RUN_STALE_RESULT_DISCARDED",
                    actor_id=str(current_user.user_id) if current_user else "system",
                    resource_type="test_run",
                    resource_id=str(test_run_id),
                    outcome="skipped",
                    metadata={
                        "execution_id": execution_id,
                        "discarded_status": exec_result.overall_status.value,
                    },
                )
                raise ConflictError(
                    code="TEST_RUN_CANCELLED",
                    message="Test run was cancelled during execution; stale result discarded.",
                )

            # 9. Persist normalized results, metrics, evidence, and final TestRun status atomically
            processing_report = ResultProcessingService.process_execution_result(
                db,
                execution_result=exec_result,
                evidence_store=evidence_store,
                execution_request=request,
                task_id_map=resolved_task_map,
                execution_id_map=resolved_exec_map,
                current_user=current_user,
                on_duplicate=on_duplicate,
                update_run_status=True,
                allow_cancelled_evidence=allow_cancelled_evidence,
                strict_task_references=strict_task_references,
                strict_workflow_references=strict_workflow_references,
                extra_secrets=secret_list,
            )

            completed_at = _ensure_utc(exec_result.completed_at) or datetime.now(timezone.utc)
            if completed_at < started_at:
                completed_at = started_at
            duration_ms = round((completed_at - started_at).total_seconds() * 1000.0, 3)

            err_cat: Optional[str] = None
            err_msg: Optional[str] = None
            if exec_result.errors:
                first_err = exec_result.errors[0]
                err_cat = str(first_err.get("error_code") or "engine_failure").lower()
                raw_msg = str(first_err.get("message") or "")
                err_msg = sanitize_text_secrets(raw_msg, extra_secrets=secret_list) if raw_msg else None
            elif exec_result.overall_status == ExecutionStatus.CANCELLED:
                err_cat = "cancelled"

            logger.info(
                "orchestration_completed",
                test_run_id=str(test_run_id),
                execution_id=execution_id,
                engines=[e.value for e in exec_result.engines_used],
                final_status=exec_result.overall_status.value,
                run_status=processing_report.run_status,
                duration_ms=duration_ms,
                error_category=err_cat,
            )
            log_audit_event(
                "TEST_RUN_ORCHESTRATE",
                actor_id=str(current_user.user_id) if current_user else "system",
                resource_type="test_run",
                resource_id=str(test_run_id),
                outcome="success" if exec_result.overall_status in (ExecutionStatus.COMPLETED, ExecutionStatus.CANCELLED) else "partial",
                metadata={
                    "execution_id": execution_id,
                    "final_status": exec_result.overall_status.value,
                    "run_status": processing_report.run_status,
                    "duration_ms": duration_ms,
                    "error_category": err_cat,
                },
            )

            return OrchestrationOutcome(
                test_run_id=test_run_id,
                execution_id=execution_id,
                correlation_id=effective_corr_id,
                final_status=exec_result.overall_status,
                run_status=processing_report.run_status,
                engines_used=list(exec_result.engines_used),
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=duration_ms,
                error_category=err_cat,
                error_message=err_msg,
                execution_result=exec_result,
                processing_report=processing_report,
            )

        except Exception as exc:
            err_cat = _derive_error_category(exc)
            now = datetime.now(timezone.utc)
            duration_ms = round(max(0.0, (now - started_at).total_seconds() * 1000.0), 3)

            # Avoid transitioning state on rejected duplicate/invalid-state/auth/missing-run errors
            # or when a timed-out engine worker is still active beyond the cleanup grace period.
            skip_mark_failed = (
                isinstance(exc, (NotFoundError, ConflictError))
                or (
                    isinstance(exc, EngineExecutionFailedError)
                    and exc.error_code == "EXECUTION_TIMEOUT_CLEANUP_PENDING"
                )
                or (
                    isinstance(exc, AppError) and exc.code in {
                        "INSUFFICIENT_PERMISSIONS",
                        "FORBIDDEN_PROJECT_ACCESS",
                        "TEST_RUN_ALREADY_RUNNING",
                        "INVALID_RUN_STATE",
                        "TEST_RUN_CANCELLED",
                    }
                )
            )
            if not skip_mark_failed:
                self._mark_run_failed_if_active(db, test_run_id, now)

            safe_msg = sanitize_text_secrets(str(exc), extra_secrets=secret_list)
            logger.error(
                "orchestration_failed",
                test_run_id=str(test_run_id),
                execution_id=execution_id,
                engines=[e.value for e in required_engines],
                duration_ms=duration_ms,
                error_category=err_cat,
                error_type=type(exc).__name__,
                error_message=safe_msg,
            )
            raise
        finally:
            if lock_token is not None:
                cache.release_lock(lock_key, lock_token)
            correlation_id_ctx.reset(corr_token)

    def cancel_test_run(
        self,
        db: Session,
        *,
        test_run_id: uuid.UUID,
        current_user: Optional[User] = None,
        engine_types: Optional[List[EngineType]] = None,
        execution_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        require_distributed_signal: bool = False,
    ) -> CancellationOutcome:
        """
        Mark a queued/running TestRun as 'cancelled' FIRST, publish a bounded shared cancellation
        signal for remote workers, then forward cancellation to local engines.

        Persisting 'cancelled' prior to signalling workers guarantees concurrent completion checks
        discard stale non-cancelled results.
        """
        effective_corr_id = correlation_id or correlation_id_ctx.get("-")
        if effective_corr_id == "-":
            effective_corr_id = str(uuid.uuid4())
        corr_token = correlation_id_ctx.set(effective_corr_id)

        try:
            run = self._load_authorized_run(db, test_run_id, current_user, require_writer=True)

            if run.status in {"completed", "failed"}:
                raise ConflictError(
                    code="INVALID_RUN_STATE",
                    message=f"Cannot cancel a test run that is already in state '{run.status}'.",
                )

            already_cancelled = run.status == "cancelled"
            if not already_cancelled:
                run.status = "cancelled"
                if run.started_at is not None and run.completed_at is None:
                    now = datetime.now(timezone.utc)
                    started_utc = _ensure_utc(run.started_at)
                    run.completed_at = max(started_utc, now) if started_utc else now
                db.commit()
                db.refresh(run)

            actor_id = str(current_user.user_id) if current_user else "system"
            signal_redis_backed = get_cache_backend().request_cancellation(
                str(test_run_id),
                execution_id=execution_id,
                actor_id=actor_id,
                ttl_seconds=3600,
                require_distributed=require_distributed_signal,
            )

            engine_cancel_results = self._execution_manager.cancel(
                test_run_id,
                engine_types=engine_types,
            )

            logger.info(
                "orchestration_cancelled",
                test_run_id=str(test_run_id),
                already_cancelled=already_cancelled,
                signal_redis_backed=signal_redis_backed,
                engine_cancel_results={k.value: v for k, v in engine_cancel_results.items()},
            )
            log_audit_event(
                "TEST_RUN_CANCEL",
                actor_id=actor_id,
                resource_type="test_run",
                resource_id=str(test_run_id),
                metadata={
                    "already_cancelled": already_cancelled,
                    "signal_redis_backed": signal_redis_backed,
                    "engines_notified": [k.value for k in engine_cancel_results],
                },
            )

            return CancellationOutcome(
                test_run_id=test_run_id,
                correlation_id=effective_corr_id,
                run_status=run.status,
                engine_cancel_results=engine_cancel_results,
                already_cancelled=already_cancelled,
                signal_redis_backed=signal_redis_backed,
            )
        finally:
            correlation_id_ctx.reset(corr_token)
