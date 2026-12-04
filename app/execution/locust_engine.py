"""Locust execution engine adapter foundation for TestPilot AI (Phase 1.2).

Strictly validates target URLs, workload limits, and declarative HTTP workflow steps
without using eval()/exec() and without logging sensitive request parameters or credentials.
"""

import importlib.metadata
import importlib.util
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse
import uuid
from pydantic import BaseModel, Field
from app.core.exceptions import SSRFBlockedError
from app.core.logging import get_logger
from app.core.security import validate_target_url
from app.execution.base import ExecutionEngine
from app.execution.contracts import (
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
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


class LocustRunPlan(BaseModel):
    """Validated, declarative Locust workload configuration derived from ExecutionRequest inputs."""

    target_base_url: str
    virtual_users: int = Field(ge=1, le=MAX_VIRTUAL_USERS)
    duration_seconds: int = Field(gt=0, le=MAX_DURATION_SECONDS)
    ramp_up_seconds: int = Field(default=0, ge=0, le=MAX_DURATION_SECONDS)
    spawn_rate: float = Field(gt=0.0, le=MAX_SPAWN_RATE)
    tasks_count: int = Field(ge=1)


class LocustExecutionEngine(ExecutionEngine):
    """
    ExecutionEngine adapter for Locust API-level concurrent virtual-user simulation.

    Phase 1.2 implements identity, dependency health checks, strict SSRF/workload/step
    validation, and ExecutionManager registration compatibility. Full Locust runner lifecycle
    is deferred to the subsequent Locust execution phase.
    """

    def __init__(self, locust_module_name: str = "locust") -> None:
        self._locust_module_name = locust_module_name

    @property
    def engine_type(self) -> EngineType:
        return EngineType.LOCUST

    @property
    def engine_name(self) -> str:
        return "Locust API Simulation Engine"

    def _detect_locust_version(self) -> Optional[str]:
        spec = importlib.util.find_spec(self._locust_module_name)
        if spec is None:
            return None
        try:
            return importlib.metadata.version(self._locust_module_name)
        except importlib.metadata.PackageNotFoundError:
            return "installed"

    def health_check(self) -> EngineHealthStatus:
        """Verify whether the Locust runtime dependency is installed and importable."""
        version = self._detect_locust_version()
        if version is None:
            return EngineHealthStatus(
                engine_type=self.engine_type,
                engine_name=self.engine_name,
                available=False,
                version=None,
                details={"reason": f"Python package '{self._locust_module_name}' is not installed."},
            )
        return EngineHealthStatus(
            engine_type=self.engine_type,
            engine_name=self.engine_name,
            available=True,
            version=version,
            details={"module": self._locust_module_name},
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
            # Absolute URL step targets must pass SSRF validation AND stay strictly within target_base_url origin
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

        if not (1 <= task.virtual_users <= MAX_VIRTUAL_USERS):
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
        snap = configuration_snapshot or {}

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
            spawn_rate = round(max(0.1, min(MAX_SPAWN_RATE, float(snapshot_vus) / float(ramp_up_seconds))), 4)
        else:
            spawn_rate = float(min(MAX_SPAWN_RATE, snapshot_vus))

        return LocustRunPlan(
            target_base_url=safe_url,
            virtual_users=snapshot_vus,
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

    def execute(
        self,
        test_run_id: uuid.UUID,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> EngineExecutionResult:
        """
        Validate Locust runtime availability and configuration.

        Full live load execution will be implemented in the subsequent Locust runner phase.
        """
        health = self.health_check()
        if not health.available:
            raise EngineUnavailableError(
                health.details.get("reason", "Locust dependency is not available."),
                engine_type=self.engine_type.value,
            )

        self.validate_configuration(target_base_url, tasks, configuration_snapshot)

        raise EngineExecutionFailedError(
            "Locust live workload execution is not yet enabled in Phase 1.2 adapter foundation.",
            engine_type=self.engine_type.value,
            error_code="LOCUST_EXECUTION_NOT_IMPLEMENTED",
        )


def register_locust_engine(
    manager: ExecutionManager,
    engine: Optional[LocustExecutionEngine] = None,
) -> LocustExecutionEngine:
    """Register a LocustExecutionEngine instance with ExecutionManager without starting execution."""
    adapter = engine or LocustExecutionEngine()
    manager.register_engine(adapter)
    return adapter
