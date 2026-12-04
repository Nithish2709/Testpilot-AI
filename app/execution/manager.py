"""ExecutionManager — engine registry, validation, routing, and multi-engine coordination."""

from datetime import datetime, timezone
from typing import Dict, List, Optional
import uuid
from app.core.logging import get_logger
from app.execution.base import ExecutionEngine
from app.execution.contracts import (
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    StepStatus,
)
from app.execution.exceptions import (
    EngineUnavailableError,
    ExecutionError,
    InvalidExecutionConfigError,
    UnknownEngineError,
)

logger = get_logger("execution_manager")


class ExecutionManager:
    """
    Central coordinator responsible for registering execution engines, resolving required engines
    for an ExecutionRequest, checking availability, validating configurations, and aggregating
    standardized outcomes without knowing Locust or Playwright internals.
    """

    def __init__(self, engines: Optional[List[ExecutionEngine]] = None) -> None:
        self._engines: Dict[EngineType, ExecutionEngine] = {}
        for engine in engines or []:
            self.register_engine(engine)

    def register_engine(self, engine: ExecutionEngine) -> None:
        """Register or replace an execution engine adapter keyed by its engine_type."""
        self._engines[engine.engine_type] = engine

    def unregister_engine(self, engine_type: EngineType) -> None:
        """Remove an execution engine from the registry."""
        self._engines.pop(engine_type, None)

    def list_engines(self) -> List[EngineType]:
        """Return currently registered engine types."""
        return list(self._engines.keys())

    def get_engine(self, engine_type: EngineType) -> ExecutionEngine:
        """Return the registered engine for engine_type or raise UnknownEngineError."""
        engine = self._engines.get(engine_type)
        if engine is None:
            raise UnknownEngineError(
                f"Execution engine '{engine_type.value}' is not registered.",
                engine_type=engine_type.value,
            )
        return engine

    def check_engine_health(self) -> Dict[EngineType, EngineHealthStatus]:
        """Query health status across all registered engines."""
        return {etype: eng.health_check() for etype, eng in self._engines.items()}

    def determine_required_engines(self, request: ExecutionRequest) -> List[EngineType]:
        """Determine unique required engine types in deterministic task order."""
        seen: List[EngineType] = []
        for task in request.tasks:
            if task.engine_type not in seen:
                seen.append(task.engine_type)
        return seen

    def _partition_tasks(self, request: ExecutionRequest) -> Dict[EngineType, List[EngineTaskSpec]]:
        grouped: Dict[EngineType, List[EngineTaskSpec]] = {}
        for task in request.tasks:
            grouped.setdefault(task.engine_type, []).append(task)
        return grouped

    def validate_request(self, request: ExecutionRequest) -> List[EngineType]:
        """
        Verify every required engine is registered, healthy/available, and accepts its task configs.

        Returns the ordered list of required EngineTypes.
        """
        required = self.determine_required_engines(request)
        if not required:
            raise InvalidExecutionConfigError("ExecutionRequest must specify at least one task.")

        grouped = self._partition_tasks(request)

        for engine_type in required:
            engine = self.get_engine(engine_type)
            health = engine.health_check()
            if not health.available:
                raise EngineUnavailableError(
                    f"Execution engine '{engine_type.value}' is registered but currently unavailable.",
                    engine_type=engine_type.value,
                )
            engine.validate_configuration(
                target_base_url=request.target_base_url,
                tasks=grouped[engine_type],
                configuration_snapshot=request.configuration_snapshot,
            )

        return required

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        """
        Validate engines and coordinate execution across all required engines.

        Returns an aggregate ExecutionResult combining all engine outcomes.
        """
        required_engines = self.validate_request(request)
        grouped_tasks = self._partition_tasks(request)

        run_started_at = datetime.now(timezone.utc)
        engine_results: Dict[EngineType, EngineExecutionResult] = {}
        errors: List[Dict[str, str]] = []

        for engine_type in required_engines:
            engine = self.get_engine(engine_type)
            logger.info(
                "execution_engine_started",
                test_run_id=str(request.test_run_id),
                engine_type=engine_type.value,
                task_count=len(grouped_tasks[engine_type]),
            )
            try:
                result = engine.execute(
                    test_run_id=request.test_run_id,
                    target_base_url=request.target_base_url,
                    tasks=grouped_tasks[engine_type],
                    configuration_snapshot=request.configuration_snapshot,
                )
                engine_results[engine_type] = result
                if result.status in (ExecutionStatus.FAILED, ExecutionStatus.CANCELLED) and result.error_message:
                    errors.append(
                        {
                            "engine_type": engine_type.value,
                            "error_code": "ENGINE_REPORTED_FAILURE",
                            "message": result.error_message,
                        }
                    )
                if request.fail_fast and result.status == ExecutionStatus.FAILED:
                    break
            except ExecutionError as exc:
                errors.append(
                    {
                        "engine_type": engine_type.value,
                        "error_code": exc.error_code,
                        "message": exc.message,
                    }
                )
                now = datetime.now(timezone.utc)
                engine_results[engine_type] = EngineExecutionResult(
                    engine_type=engine_type,
                    status=ExecutionStatus.FAILED,
                    started_at=now,
                    completed_at=now,
                    error_message=exc.message,
                )
                if request.fail_fast:
                    break
            except Exception as exc:
                errors.append(
                    {
                        "engine_type": engine_type.value,
                        "error_code": "UNEXPECTED_ENGINE_ERROR",
                        "message": f"{type(exc).__name__}: {exc}",
                    }
                )
                now = datetime.now(timezone.utc)
                engine_results[engine_type] = EngineExecutionResult(
                    engine_type=engine_type,
                    status=ExecutionStatus.FAILED,
                    started_at=now,
                    completed_at=now,
                    error_message=str(exc),
                )
                if request.fail_fast:
                    break

        run_completed_at = datetime.now(timezone.utc)
        overall_status = self._derive_overall_status(required_engines, engine_results)
        total_checks, passed_checks, failed_checks = self._aggregate_check_counts(engine_results)

        return ExecutionResult(
            test_run_id=request.test_run_id,
            overall_status=overall_status,
            started_at=run_started_at,
            completed_at=run_completed_at,
            engines_used=list(engine_results.keys()),
            engine_results=engine_results,
            total_checks=total_checks,
            passed_checks=passed_checks,
            failed_checks=failed_checks,
            errors=errors,
        )

    def cancel(self, test_run_id: uuid.UUID, engine_types: Optional[List[EngineType]] = None) -> Dict[EngineType, bool]:
        """Forward a cancellation request to target engines."""
        targets = engine_types or self.list_engines()
        outcomes: Dict[EngineType, bool] = {}
        for etype in targets:
            engine = self._engines.get(etype)
            if engine is not None:
                outcomes[etype] = engine.cancel(test_run_id)
        return outcomes

    @staticmethod
    def _derive_overall_status(
        required: List[EngineType],
        results: Dict[EngineType, EngineExecutionResult],
    ) -> ExecutionStatus:
        statuses = [res.status for res in results.values()]
        if not statuses:
            return ExecutionStatus.FAILED
        if all(s == ExecutionStatus.COMPLETED for s in statuses) and len(results) == len(required):
            return ExecutionStatus.COMPLETED
        if all(s == ExecutionStatus.CANCELLED for s in statuses):
            return ExecutionStatus.CANCELLED
        if all(s == ExecutionStatus.FAILED for s in statuses):
            return ExecutionStatus.FAILED
        return ExecutionStatus.PARTIAL

    @staticmethod
    def _aggregate_check_counts(results: Dict[EngineType, EngineExecutionResult]) -> tuple[int, int, int]:
        total = 0
        passed = 0
        failed = 0
        for engine_res in results.values():
            for outcome in engine_res.step_outcomes:
                total += 1
                if outcome.status == StepStatus.PASSED:
                    passed += 1
                elif outcome.status in (StepStatus.FAILED, StepStatus.ERROR):
                    failed += 1
        return total, passed, failed
