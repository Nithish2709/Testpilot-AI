"""Locust execution engine adapter using process-isolated child workers (Phase 2.2).

The parent process performs configuration and SSRF validation, manages dedicated child
worker OS processes via safe JSON IPC files, handles timeouts and graceful/forced
cancellation per test_run_id, and never imports locust or gevent directly.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse
import uuid
from pydantic import BaseModel, Field, ValidationError
from app.core.exceptions import SSRFBlockedError
from app.core.logging import get_logger
from app.core.security import validate_target_url
from app.execution.base import ExecutionEngine
from app.execution.contracts import (
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    ExecutionStatus,
    MetricSample,
    StepOutcome,
    WorkflowStepSpec,
)
from app.execution.exceptions import (
    EngineExecutionFailedError,
    EngineUnavailableError,
    InvalidExecutionConfigError,
)
from app.execution.manager import ExecutionManager

logger = get_logger("locust_engine")

ALLOWED_HTTP_METHODS: Set[str] = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
MAX_VIRTUAL_USERS = 500
MAX_DURATION_SECONDS = 86400
MAX_SPAWN_RATE = 500.0
DEFAULT_MAX_RECORDED_STEP_OUTCOMES = 500
DEFAULT_WORKER_ENTRYPOINT = Path(__file__).resolve().with_name("locust_worker.py")
REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class LocustRunPlan(BaseModel):
    """Validated, declarative Locust workload configuration derived from ExecutionRequest inputs."""

    target_base_url: str
    virtual_users: int = Field(ge=1, le=MAX_VIRTUAL_USERS)
    allocated_virtual_users: int = Field(ge=1, le=MAX_VIRTUAL_USERS)
    configured_virtual_users: int = Field(ge=1, le=MAX_VIRTUAL_USERS)
    strict_allocation: bool = False
    duration_seconds: int = Field(gt=0, le=MAX_DURATION_SECONDS)
    ramp_up_seconds: int = Field(default=0, ge=0, le=MAX_DURATION_SECONDS)
    spawn_rate: float = Field(gt=0.0, le=MAX_SPAWN_RATE)
    tasks_count: int = Field(ge=1)


@dataclass
class _ActiveWorkerHandle:
    test_run_id: uuid.UUID
    process: subprocess.Popen
    stop_flag_path: Path
    cancel_requested: bool = False


class LocustExecutionEngine(ExecutionEngine):
    """
    ExecutionEngine adapter that runs Locust workloads in isolated OS child processes.

    The parent process never imports locust or applies gevent monkey-patching, keeping
    FastAPI/asyncio/SQLAlchemy networking cleanly isolated from gevent.
    """

    def __init__(
        self,
        locust_module_name: str = "locust",
        worker_entrypoint: Optional[Path | str] = None,
        grace_period_seconds: float = 3.0,
        execution_timeout_buffer_seconds: float = 25.0,
        max_recorded_step_outcomes: int = DEFAULT_MAX_RECORDED_STEP_OUTCOMES,
        poll_interval_seconds: float = 0.05,
    ) -> None:
        self._locust_module_name = locust_module_name
        self._worker_entrypoint = Path(worker_entrypoint) if worker_entrypoint else DEFAULT_WORKER_ENTRYPOINT
        self._grace_period_seconds = max(0.1, float(grace_period_seconds))
        self._execution_timeout_buffer_seconds = max(0.1, float(execution_timeout_buffer_seconds))
        self._max_recorded_step_outcomes = max(1, int(max_recorded_step_outcomes))
        self._poll_interval_seconds = max(0.01, float(poll_interval_seconds))
        self._lock = threading.Lock()
        self._active_workers: Dict[uuid.UUID, _ActiveWorkerHandle] = {}
        self._pre_cancelled_runs: Set[uuid.UUID] = set()

    @property
    def engine_type(self) -> EngineType:
        return EngineType.LOCUST

    @property
    def engine_name(self) -> str:
        return "Locust API Simulation Engine (Process-Isolated)"

    def _detect_locust_version(self) -> Optional[str]:
        spec = importlib.util.find_spec(self._locust_module_name)
        if spec is None:
            return None
        try:
            return importlib.metadata.version(self._locust_module_name)
        except importlib.metadata.PackageNotFoundError:
            return "installed"

    def health_check(self) -> EngineHealthStatus:
        """Verify Locust package metadata and worker script availability without importing Locust."""
        version = self._detect_locust_version()
        if version is None:
            return EngineHealthStatus(
                engine_type=self.engine_type,
                engine_name=self.engine_name,
                available=False,
                version=None,
                details={"reason": f"Python package '{self._locust_module_name}' is not installed."},
            )
        if not self._worker_entrypoint.is_file():
            return EngineHealthStatus(
                engine_type=self.engine_type,
                engine_name=self.engine_name,
                available=False,
                version=version,
                details={"reason": f"Worker entrypoint missing: {self._worker_entrypoint}"},
            )
        return EngineHealthStatus(
            engine_type=self.engine_type,
            engine_name=self.engine_name,
            available=True,
            version=version,
            details={"module": self._locust_module_name, "process_isolated": True},
        )

    def _validate_target_base_url(self, target_base_url: str) -> str:
        try:
            return validate_target_url(target_base_url, resolve_dns=True)
        except SSRFBlockedError as exc:
            raise InvalidExecutionConfigError(
                f"Target URL blocked by SSRF security policy: {exc.message}",
                engine_type=self.engine_type.value,
            ) from exc

    def _validate_step_target(self, step: WorkflowStepSpec, base_url: str) -> None:
        if not step.target or not step.target.strip():
            raise InvalidExecutionConfigError(
                f"Step {step.step_order} ('{step.action}') requires a non-empty HTTP endpoint target.",
                engine_type=self.engine_type.value,
            )

        target = step.target.strip()
        if any(ch.isspace() for ch in target):
            raise InvalidExecutionConfigError(
                f"Step {step.step_order} endpoint target contains invalid whitespace characters.",
                engine_type=self.engine_type.value,
            )

        parsed_target = urlparse(target)
        if parsed_target.scheme or parsed_target.netloc:
            try:
                validate_target_url(target, resolve_dns=True)
            except SSRFBlockedError as exc:
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} target disallowed by SSRF policy: {exc.message}",
                    engine_type=self.engine_type.value,
                ) from exc

            parsed_base = urlparse(base_url)
            if (
                parsed_target.scheme.lower() != parsed_base.scheme.lower()
                or parsed_target.netloc.lower() != parsed_base.netloc.lower()
            ):
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} absolute target origin must match authorized target_base_url.",
                    engine_type=self.engine_type.value,
                )
        elif not target.startswith("/"):
            raise InvalidExecutionConfigError(
                f"Step {step.step_order} relative target '{target}' must start with '/'.",
                engine_type=self.engine_type.value,
            )

    def _validate_task(self, task: EngineTaskSpec, base_url: str) -> None:
        if task.engine_type != EngineType.LOCUST:
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' has engine_type '{task.engine_type.value}', expected 'locust'.",
                engine_type=self.engine_type.value,
            )

        if not isinstance(task.virtual_users, int) or isinstance(task.virtual_users, bool) or not (1 <= task.virtual_users <= MAX_VIRTUAL_USERS):
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' virtual_users must be between 1 and {MAX_VIRTUAL_USERS}.",
                engine_type=self.engine_type.value,
            )

        if not task.steps:
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' must define at least one workflow step.",
                engine_type=self.engine_type.value,
            )

        required_params = task.execution_parameters.get("required_parameters")
        if required_params is not None and not isinstance(required_params, list):
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' execution_parameters.required_parameters must be a list of parameter names.",
                engine_type=self.engine_type.value,
            )

        supplied_params = task.execution_parameters.get("params") or {}
        if not isinstance(supplied_params, dict):
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' execution_parameters.params must be a key-value mapping.",
                engine_type=self.engine_type.value,
            )

        headers_param = task.execution_parameters.get("headers")
        if headers_param is not None and not isinstance(headers_param, dict):
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' execution_parameters.headers must be a key-value mapping.",
                engine_type=self.engine_type.value,
            )

        require_payload = bool(task.execution_parameters.get("require_payload", False))

        for step in task.steps:
            method = (step.method or "").strip().upper()
            if not method or method not in ALLOWED_HTTP_METHODS:
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} in task '{task.task_id}' specifies invalid or missing HTTP method '{step.method}'.",
                    engine_type=self.engine_type.value,
                )

            self._validate_step_target(step, base_url)

            if require_payload and method in {"POST", "PUT", "PATCH"} and step.payload is None:
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} ({method}) in task '{task.task_id}' requires a request payload.",
                    engine_type=self.engine_type.value,
                )

        if required_params:
            combined_keys = set(supplied_params.keys()) | {
                k for s in task.steps for k in (s.payload or {}).keys()
            }
            missing = [str(p) for p in required_params if p not in combined_keys]
            if missing:
                raise InvalidExecutionConfigError(
                    f"Task '{task.task_id}' is missing required request parameters: {', '.join(missing)}.",
                    engine_type=self.engine_type.value,
                )

    def build_validated_plan(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> LocustRunPlan:
        """Validate all inputs and return a declarative LocustRunPlan without touching secrets or executing code."""
        safe_url = self._validate_target_base_url(target_base_url)

        if not tasks:
            raise InvalidExecutionConfigError(
                "Locust engine requires at least one assigned EngineTaskSpec.",
                engine_type=self.engine_type.value,
            )

        for task in tasks:
            self._validate_task(task, safe_url)

        allocated_vus = sum(t.virtual_users for t in tasks)
        if not (1 <= allocated_vus <= MAX_VIRTUAL_USERS):
            raise InvalidExecutionConfigError(
                f"Sum of task virtual_users ({allocated_vus}) must be between 1 and {MAX_VIRTUAL_USERS}.",
                engine_type=self.engine_type.value,
            )

        snap = configuration_snapshot or {}
        strict_allocation = snap.get("strict_allocation", False)
        if not isinstance(strict_allocation, bool):
            raise InvalidExecutionConfigError(
                "configuration_snapshot.strict_allocation must be a boolean.",
                engine_type=self.engine_type.value,
            )

        if "locust_virtual_users" in snap:
            locust_vus = snap["locust_virtual_users"]
            if not isinstance(locust_vus, int) or isinstance(locust_vus, bool) or not (1 <= locust_vus <= MAX_VIRTUAL_USERS):
                raise InvalidExecutionConfigError(
                    f"configuration_snapshot.locust_virtual_users must be an integer between 1 and {MAX_VIRTUAL_USERS}.",
                    engine_type=self.engine_type.value,
                )
            if allocated_vus != locust_vus:
                raise InvalidExecutionConfigError(
                    f"Sum of Locust task virtual_users ({allocated_vus}) must equal configured locust_virtual_users ({locust_vus}).",
                    engine_type=self.engine_type.value,
                )

        snapshot_vus = snap.get("virtual_users", allocated_vus)
        if not isinstance(snapshot_vus, int) or isinstance(snapshot_vus, bool) or not (1 <= snapshot_vus <= MAX_VIRTUAL_USERS):
            raise InvalidExecutionConfigError(
                f"configuration_snapshot.virtual_users must be an integer between 1 and {MAX_VIRTUAL_USERS}.",
                engine_type=self.engine_type.value,
            )
        if allocated_vus > snapshot_vus:
            raise InvalidExecutionConfigError(
                f"Sum of task virtual_users ({allocated_vus}) exceeds configured virtual_users ({snapshot_vus}).",
                engine_type=self.engine_type.value,
            )
        if strict_allocation and allocated_vus != snapshot_vus:
            raise InvalidExecutionConfigError(
                f"Strict allocation enabled: sum of task virtual_users ({allocated_vus}) must equal configured virtual_users ({snapshot_vus}).",
                engine_type=self.engine_type.value,
            )

        duration_seconds = snap.get("duration_seconds")
        if not isinstance(duration_seconds, int) or isinstance(duration_seconds, bool) or not (1 <= duration_seconds <= MAX_DURATION_SECONDS):
            raise InvalidExecutionConfigError(
                f"configuration_snapshot.duration_seconds must be an integer between 1 and {MAX_DURATION_SECONDS}.",
                engine_type=self.engine_type.value,
            )

        ramp_up_seconds = snap.get("ramp_up_seconds", 0)
        if not isinstance(ramp_up_seconds, int) or isinstance(ramp_up_seconds, bool) or ramp_up_seconds < 0:
            raise InvalidExecutionConfigError(
                "configuration_snapshot.ramp_up_seconds must be a non-negative integer.",
                engine_type=self.engine_type.value,
            )
        if ramp_up_seconds > duration_seconds:
            raise InvalidExecutionConfigError(
                "configuration_snapshot.ramp_up_seconds cannot exceed duration_seconds.",
                engine_type=self.engine_type.value,
            )

        raw_spawn_rate = snap.get("spawn_rate")
        if raw_spawn_rate is not None:
            if not isinstance(raw_spawn_rate, (int, float)) or isinstance(raw_spawn_rate, bool) or raw_spawn_rate <= 0:
                raise InvalidExecutionConfigError(
                    "configuration_snapshot.spawn_rate must be a positive number.",
                    engine_type=self.engine_type.value,
                )
            if float(raw_spawn_rate) > MAX_SPAWN_RATE:
                raise InvalidExecutionConfigError(
                    f"configuration_snapshot.spawn_rate cannot exceed {MAX_SPAWN_RATE} users/sec.",
                    engine_type=self.engine_type.value,
                )
            spawn_rate = float(raw_spawn_rate)
        elif ramp_up_seconds > 0:
            spawn_rate = round(max(0.1, min(MAX_SPAWN_RATE, float(allocated_vus) / float(ramp_up_seconds))), 4)
        else:
            spawn_rate = float(min(MAX_SPAWN_RATE, allocated_vus))

        return LocustRunPlan(
            target_base_url=safe_url,
            virtual_users=allocated_vus,
            allocated_virtual_users=allocated_vus,
            configured_virtual_users=snapshot_vus,
            strict_allocation=strict_allocation,
            duration_seconds=duration_seconds,
            ramp_up_seconds=ramp_up_seconds,
            spawn_rate=spawn_rate,
            tasks_count=len(tasks),
        )

    def validate_configuration(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> None:
        """Validate Locust configuration and workflow definitions prior to execution."""
        plan = self.build_validated_plan(target_base_url, tasks, configuration_snapshot)
        logger.info(
            "locust_configuration_validated",
            virtual_users=plan.virtual_users,
            duration_seconds=plan.duration_seconds,
            spawn_rate=plan.spawn_rate,
            tasks_count=plan.tasks_count,
        )

    @staticmethod
    def _signal_graceful_stop(handle: _ActiveWorkerHandle) -> None:
        handle.cancel_requested = True
        try:
            handle.stop_flag_path.write_text("stop", encoding="utf-8")
        except Exception:
            pass
        # On POSIX systems also send SIGTERM; on Windows TerminateProcess is reserved for forced stop after grace period
        if os.name != "nt" and handle.process.poll() is None:
            try:
                handle.process.send_signal(signal.SIGTERM)
            except Exception:
                pass

    @staticmethod
    def _force_terminate_process(proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=0.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass

    def _parse_worker_output(
        self,
        output_path: Path,
        returncode: int,
        worker_pid: int,
        was_cancelled: bool,
        forced_termination: bool,
        fallback_started_at: datetime,
        plan: LocustRunPlan,
        tasks: List[EngineTaskSpec],
    ) -> EngineExecutionResult:
        if not output_path.is_file():
            if was_cancelled:
                completed_at = datetime.now(timezone.utc)
                return EngineExecutionResult(
                    engine_type=self.engine_type,
                    status=ExecutionStatus.CANCELLED,
                    started_at=fallback_started_at,
                    completed_at=max(fallback_started_at, completed_at),
                    error_message="Worker forcefully terminated after cancellation grace period." if forced_termination else None,
                    metadata={
                        "forced_termination": forced_termination,
                        "returncode": returncode,
                        "process_pid": worker_pid,
                        "allocation_mode": "fixed_count",
                        "requested_virtual_users": plan.allocated_virtual_users,
                        "configured_virtual_users": plan.configured_virtual_users,
                        "actual_spawned_virtual_users": 0,
                        "spawning_completed": False,
                        "allocation_verified": False,
                        "workflow_allocations": [
                            {
                                "task_id": t.task_id,
                                "workflow_id": str(t.workflow_id),
                                "persona_name": t.persona_name or t.task_id[:8],
                                "requested_virtual_users": t.virtual_users,
                                "actual_spawned_virtual_users": 0,
                                "exact_match": False,
                            }
                            for t in tasks
                        ],
                    },
                )
            raise EngineExecutionFailedError(
                f"Locust worker process terminated unexpectedly (exit code {returncode}) without producing results.",
                engine_type=self.engine_type.value,
                error_code="WORKER_CRASHED",
            )

        try:
            payload = json.loads(output_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise EngineExecutionFailedError(
                f"Locust worker emitted malformed JSON output: {type(exc).__name__}",
                engine_type=self.engine_type.value,
                error_code="WORKER_INVALID_OUTPUT",
            ) from exc

        if not isinstance(payload, dict):
            raise EngineExecutionFailedError(
                "Locust worker JSON output root must be an object.",
                engine_type=self.engine_type.value,
                error_code="WORKER_INVALID_OUTPUT",
            )

        status_raw = payload.get("status", "failed")
        if payload.get("success") is False and status_raw == "failed" and not was_cancelled:
            raise EngineExecutionFailedError(
                str(payload.get("error_message") or "Locust worker reported an execution failure."),
                engine_type=self.engine_type.value,
                error_code=str(payload.get("error_code") or "WORKER_RUNTIME_ERROR"),
            )

        try:
            outcomes = [StepOutcome.model_validate(item) for item in payload.get("step_outcomes") or []]
            metrics = [MetricSample.model_validate(item) for item in payload.get("metrics") or []]
            started_at = datetime.fromisoformat(payload["started_at"]) if payload.get("started_at") else fallback_started_at
            completed_at = datetime.fromisoformat(payload["completed_at"]) if payload.get("completed_at") else datetime.now(timezone.utc)
            if completed_at < started_at:
                completed_at = started_at
            status_enum = ExecutionStatus.CANCELLED if was_cancelled else ExecutionStatus(status_raw)
            metadata = dict(payload.get("metadata") or {})
            metadata["forced_termination"] = forced_termination
            metadata.setdefault("process_pid", worker_pid)
            metadata.setdefault("configured_virtual_users", plan.configured_virtual_users)
            metadata.setdefault("strict_allocation", plan.strict_allocation)
            metadata.setdefault("under_allocated", plan.allocated_virtual_users < plan.configured_virtual_users)

            return EngineExecutionResult(
                engine_type=self.engine_type,
                status=status_enum,
                started_at=started_at,
                completed_at=completed_at,
                step_outcomes=outcomes,
                metrics=metrics,
                evidence=[],
                error_message=payload.get("error_message"),
                metadata=metadata,
            )
        except (ValueError, ValidationError) as exc:
            raise EngineExecutionFailedError(
                f"Failed to validate Locust worker result contract: {type(exc).__name__}",
                engine_type=self.engine_type.value,
                error_code="WORKER_CONTRACT_VALIDATION_FAILED",
            ) from exc

    def execute(
        self,
        test_run_id: uuid.UUID,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> EngineExecutionResult:
        """
        Execute validated declarative workflows in an isolated Locust OS child process.

        Monitors worker completion, handles timeouts and cancellation with bounded grace
        periods, and maps safe JSON output into EngineExecutionResult.
        """
        health = self.health_check()
        if not health.available:
            raise EngineUnavailableError(
                health.details.get("reason", "Locust dependency is not available."),
                engine_type=self.engine_type.value,
            )

        plan = self.build_validated_plan(target_base_url, tasks, configuration_snapshot)
        started_at = datetime.now(timezone.utc)

        with self._lock:
            if test_run_id in self._pre_cancelled_runs:
                self._pre_cancelled_runs.discard(test_run_id)
                now = datetime.now(timezone.utc)
                return EngineExecutionResult(
                    engine_type=self.engine_type,
                    status=ExecutionStatus.CANCELLED,
                    started_at=started_at,
                    completed_at=max(started_at, now),
                    error_message="Execution cancelled prior to worker startup.",
                )

        with tempfile.TemporaryDirectory(prefix=f"tp_locust_{test_run_id.hex[:8]}_") as tmp_dir:
            tmp_path = Path(tmp_dir)
            input_path = tmp_path / "input.json"
            output_path = tmp_path / "output.json"
            stop_flag_path = tmp_path / "stop.flag"

            ipc_payload = {
                "test_run_id": str(test_run_id),
                "target_base_url": plan.target_base_url,
                "virtual_users": plan.virtual_users,
                "allocated_virtual_users": plan.allocated_virtual_users,
                "configured_virtual_users": plan.configured_virtual_users,
                "duration_seconds": plan.duration_seconds,
                "ramp_up_seconds": plan.ramp_up_seconds,
                "spawn_rate": plan.spawn_rate,
                "max_recorded_step_outcomes": self._max_recorded_step_outcomes,
                "tasks": [t.model_dump(mode="json") for t in tasks],
            }
            input_path.write_text(json.dumps(ipc_payload), encoding="utf-8")

            child_env = os.environ.copy()
            # Ensure child does NOT skip gevent monkey patching
            child_env.pop("LOCUST_SKIP_MONKEY_PATCH", None)
            existing_pp = child_env.get("PYTHONPATH", "")
            child_env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else str(REPO_ROOT)

            cmd = [
                sys.executable,
                str(self._worker_entrypoint),
                "--input",
                str(input_path),
                "--output",
                str(output_path),
                "--stop-flag",
                str(stop_flag_path),
            ]

            logger.info(
                "locust_worker_spawning",
                test_run_id=str(test_run_id),
                virtual_users=plan.virtual_users,
                duration_seconds=plan.duration_seconds,
                spawn_rate=plan.spawn_rate,
            )

            proc = subprocess.Popen(
                cmd,
                env=child_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(REPO_ROOT),
            )
            handle = _ActiveWorkerHandle(
                test_run_id=test_run_id,
                process=proc,
                stop_flag_path=stop_flag_path,
            )

            with self._lock:
                self._active_workers[test_run_id] = handle

            hard_deadline = time.monotonic() + plan.duration_seconds + self._execution_timeout_buffer_seconds
            cancel_deadline: Optional[float] = None
            timed_out = False
            forced_termination = False

            try:
                while True:
                    rc = proc.poll()
                    if rc is not None:
                        break

                    now_mono = time.monotonic()

                    if handle.cancel_requested:
                        if cancel_deadline is None:
                            cancel_deadline = now_mono + self._grace_period_seconds
                        elif now_mono >= cancel_deadline:
                            logger.warning(
                                "locust_worker_force_kill_after_cancel_grace",
                                test_run_id=str(test_run_id),
                            )
                            self._force_terminate_process(proc)
                            forced_termination = True
                            break

                    elif now_mono >= hard_deadline:
                        timed_out = True
                        logger.error("locust_worker_execution_timeout", test_run_id=str(test_run_id))
                        self._signal_graceful_stop(handle)
                        timeout_grace_end = time.monotonic() + min(self._grace_period_seconds, 1.0)
                        while proc.poll() is None and time.monotonic() < timeout_grace_end:
                            time.sleep(self._poll_interval_seconds)
                        if proc.poll() is None:
                            self._force_terminate_process(proc)
                            forced_termination = True
                        break

                    time.sleep(self._poll_interval_seconds)

                returncode = proc.poll() if proc.poll() is not None else -1
            finally:
                with self._lock:
                    self._active_workers.pop(test_run_id, None)
                    self._pre_cancelled_runs.discard(test_run_id)
                if proc.poll() is None:
                    self._force_terminate_process(proc)
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception:
                            pass

            if timed_out:
                raise EngineExecutionFailedError(
                    "Locust worker exceeded maximum configured execution timeout.",
                    engine_type=self.engine_type.value,
                    error_code="LOCUST_EXECUTION_TIMEOUT",
                )

            result = self._parse_worker_output(
                output_path=output_path,
                returncode=returncode,
                worker_pid=proc.pid,
                was_cancelled=handle.cancel_requested,
                forced_termination=forced_termination,
                fallback_started_at=started_at,
                plan=plan,
                tasks=tasks,
            )

            logger.info(
                "locust_worker_finished",
                test_run_id=str(test_run_id),
                status=result.status.value,
                forced_termination=forced_termination,
            )
            return result

    def active_run_ids(self) -> List[uuid.UUID]:
        """Return currently running test_run_ids tracked by this engine."""
        with self._lock:
            return list(self._active_workers.keys())

    def cancel(self, test_run_id: uuid.UUID) -> bool:
        """Request graceful cancellation for an active Locust child process (isolated by test_run_id)."""
        with self._lock:
            handle = self._active_workers.get(test_run_id)
            if handle is None:
                return False
            self._signal_graceful_stop(handle)
            return True


def register_locust_engine(
    manager: ExecutionManager,
    engine: Optional[LocustExecutionEngine] = None,
) -> LocustExecutionEngine:
    """Register a LocustExecutionEngine instance with ExecutionManager without starting execution."""
    adapter = engine or LocustExecutionEngine()
    manager.register_engine(adapter)
    return adapter
