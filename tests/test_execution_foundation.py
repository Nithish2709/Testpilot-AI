"""Unit tests for Phase 1.1 Execution Engine Foundation (contracts, interface, manager)."""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List
import uuid
import pytest
from pydantic import ValidationError
from app.core.exceptions import SSRFBlockedError
from app.execution import (
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    EngineUnavailableError,
    EvidenceRef,
    EvidenceType,
    ExecutionCancelledError,
    ExecutionEngine,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    ExecutionManager,
    InvalidExecutionConfigError,
    MetricSample,
    StepOutcome,
    StepStatus,
    UnknownEngineError,
    WorkflowStepSpec,
)


# ---------------------------------------------------------
# Lightweight Test Doubles (Unit Testing Architecture Only)
# ---------------------------------------------------------

class DummyEngineDouble(ExecutionEngine):
    """Minimal test double implementing the ExecutionEngine interface."""

    def __init__(
        self,
        etype: EngineType,
        available: bool = True,
        raise_on_validate: bool = False,
        raise_on_execute: bool = False,
        reported_status: ExecutionStatus = ExecutionStatus.COMPLETED,
    ) -> None:
        self._etype = etype
        self._available = available
        self._raise_on_validate = raise_on_validate
        self._raise_on_execute = raise_on_execute
        self._reported_status = reported_status
        self.executed_tasks: List[EngineTaskSpec] = []
        self.cancelled_runs: List[uuid.UUID] = []

    @property
    def engine_type(self) -> EngineType:
        return self._etype

    @property
    def engine_name(self) -> str:
        return f"TestDouble-{self._etype.value}"

    def health_check(self) -> EngineHealthStatus:
        return EngineHealthStatus(
            engine_type=self._etype,
            engine_name=self.engine_name,
            available=self._available,
            version="0.0.1-test",
        )

    def validate_configuration(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> None:
        if self._raise_on_validate:
            raise InvalidExecutionConfigError(
                "Engine-specific validation rejected task.",
                engine_type=self._etype.value,
            )

    def execute(
        self,
        test_run_id: uuid.UUID,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> EngineExecutionResult:
        if self._raise_on_execute:
            raise RuntimeError("Simulated engine crash")

        self.executed_tasks.extend(tasks)
        now = datetime.now(timezone.utc)
        outcomes = [
            StepOutcome(
                task_id=t.task_id,
                test_name=f"{self._etype.value}:{t.steps[0].action}",
                status=StepStatus.FAILED if self._reported_status == ExecutionStatus.FAILED else StepStatus.PASSED,
                latency_ms=12.5,
            )
            for t in tasks
        ]
        metrics = [MetricSample(metric_name="sample_latency", metric_value=12.5, unit="ms")]
        evidence = [
            EvidenceRef(
                evidence_type=EvidenceType.LOG_EXCERPT,
                storage_path=f"/artifacts/{test_run_id}/{self._etype.value}.log",
                content_type="text/plain",
            )
        ]
        return EngineExecutionResult(
            engine_type=self._etype,
            status=self._reported_status,
            started_at=now,
            completed_at=now + timedelta(milliseconds=50),
            step_outcomes=outcomes,
            metrics=metrics,
            evidence=evidence,
            error_message="Reported failure" if self._reported_status == ExecutionStatus.FAILED else None,
        )

    def cancel(self, test_run_id: uuid.UUID) -> bool:
        self.cancelled_runs.append(test_run_id)
        return True


def _sample_task(engine_type: EngineType = EngineType.LOCUST, vus: int = 5) -> EngineTaskSpec:
    return EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=engine_type,
        virtual_users=vus,
        steps=[WorkflowStepSpec(step_order=1, action="POST /api/login", method="POST", target="/api/login")],
    )


# ---------------------------------------------------------
# Unit Tests
# ---------------------------------------------------------

def test_execution_request_validation_valid_and_invalid():
    run_id = uuid.uuid4()
    proj_id = uuid.uuid4()

    valid_req = ExecutionRequest(
        test_run_id=run_id,
        project_id=proj_id,
        target_base_url="https://app.example.com",
        configuration_snapshot={"virtual_users": 20, "duration_seconds": 60, "ramp_up_seconds": 10},
        tasks=[_sample_task(EngineType.LOCUST, vus=15), _sample_task(EngineType.PLAYWRIGHT, vus=5)],
    )
    assert len(valid_req.tasks) == 2

    # Empty tasks rejected
    with pytest.raises(ValidationError):
        ExecutionRequest(
            test_run_id=run_id,
            project_id=proj_id,
            target_base_url="https://app.example.com",
            tasks=[],
        )

    # Sum of task VUs exceeding snapshot limit rejected
    with pytest.raises(ValidationError):
        ExecutionRequest(
            test_run_id=run_id,
            project_id=proj_id,
            target_base_url="https://app.example.com",
            configuration_snapshot={"virtual_users": 10, "duration_seconds": 60},
            tasks=[_sample_task(EngineType.LOCUST, vus=8), _sample_task(EngineType.PLAYWRIGHT, vus=5)],
        )

    # Ramp-up exceeding duration rejected
    with pytest.raises(ValidationError):
        ExecutionRequest(
            test_run_id=run_id,
            project_id=proj_id,
            target_base_url="https://app.example.com",
            configuration_snapshot={"virtual_users": 10, "duration_seconds": 30, "ramp_up_seconds": 45},
            tasks=[_sample_task(EngineType.LOCUST, vus=10)],
        )

    # Disallowed / SSRF localhost URL rejected
    with pytest.raises((ValidationError, SSRFBlockedError)):
        ExecutionRequest(
            test_run_id=run_id,
            project_id=proj_id,
            target_base_url="http://127.0.0.1:8000",
            tasks=[_sample_task()],
        )


def test_engine_abc_cannot_be_instantiated_directly():
    with pytest.raises(TypeError):
        ExecutionEngine()  # type: ignore[abstract]


def test_engine_registration_and_unknown_engine_handling():
    manager = ExecutionManager()
    assert manager.list_engines() == []

    locust_double = DummyEngineDouble(EngineType.LOCUST)
    manager.register_engine(locust_double)
    assert manager.list_engines() == [EngineType.LOCUST]
    assert manager.get_engine(EngineType.LOCUST) is locust_double

    with pytest.raises(UnknownEngineError) as exc_info:
        manager.get_engine(EngineType.PLAYWRIGHT)
    assert exc_info.value.error_code == "UNKNOWN_EXECUTION_ENGINE"

    manager.unregister_engine(EngineType.LOCUST)
    assert manager.list_engines() == []


def test_manager_validation_unavailable_and_bad_config():
    # Unavailable engine raises EngineUnavailableError before execute() runs
    unavailable_playwright = DummyEngineDouble(EngineType.PLAYWRIGHT, available=False)
    manager = ExecutionManager([unavailable_playwright])

    req = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://app.example.com",
        tasks=[_sample_task(EngineType.PLAYWRIGHT)],
    )
    with pytest.raises(EngineUnavailableError):
        manager.execute(req)

    # Engine-level configuration failure raises InvalidExecutionConfigError
    bad_config_locust = DummyEngineDouble(EngineType.LOCUST, available=True, raise_on_validate=True)
    manager.register_engine(bad_config_locust)
    req_locust = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://app.example.com",
        tasks=[_sample_task(EngineType.LOCUST)],
    )
    with pytest.raises(InvalidExecutionConfigError):
        manager.execute(req_locust)


def test_manager_hybrid_coordination_and_partial_failure_isolation():
    locust_double = DummyEngineDouble(EngineType.LOCUST, reported_status=ExecutionStatus.COMPLETED)
    playwright_double = DummyEngineDouble(EngineType.PLAYWRIGHT, reported_status=ExecutionStatus.FAILED)
    manager = ExecutionManager([locust_double, playwright_double])

    req = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://app.example.com",
        configuration_snapshot={"virtual_users": 25, "duration_seconds": 120},
        tasks=[_sample_task(EngineType.LOCUST, vus=20), _sample_task(EngineType.PLAYWRIGHT, vus=5)],
    )

    result = manager.execute(req)
    assert result.overall_status == ExecutionStatus.PARTIAL
    assert result.engines_used == [EngineType.LOCUST, EngineType.PLAYWRIGHT]
    assert result.total_checks == 2
    assert result.passed_checks == 1
    assert result.failed_checks == 1
    assert len(result.errors) == 1
    assert locust_double.executed_tasks[0].virtual_users == 20
    assert playwright_double.executed_tasks[0].virtual_users == 5


def test_manager_exception_isolation_and_fail_fast():
    crashing_locust = DummyEngineDouble(EngineType.LOCUST, raise_on_execute=True)
    healthy_playwright = DummyEngineDouble(EngineType.PLAYWRIGHT, reported_status=ExecutionStatus.COMPLETED)
    manager = ExecutionManager([crashing_locust, healthy_playwright])

    req_fail_fast = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://app.example.com",
        tasks=[_sample_task(EngineType.LOCUST), _sample_task(EngineType.PLAYWRIGHT)],
        fail_fast=True,
    )
    result = manager.execute(req_fail_fast)
    assert result.overall_status == ExecutionStatus.FAILED
    assert result.engines_used == [EngineType.LOCUST]  # Stopped before Playwright due to fail_fast
    assert len(healthy_playwright.executed_tasks) == 0


def test_manager_cancellation_forwarding():
    locust_double = DummyEngineDouble(EngineType.LOCUST)
    manager = ExecutionManager([locust_double])
    run_id = uuid.uuid4()
    outcomes = manager.cancel(run_id)
    assert outcomes == {EngineType.LOCUST: True}
    assert locust_double.cancelled_runs == [run_id]


def test_structured_result_validation_enforces_invariants():
    now = datetime.now(timezone.utc)

    # completed_at before started_at fails validation
    with pytest.raises(ValidationError):
        EngineExecutionResult(
            engine_type=EngineType.LOCUST,
            status=ExecutionStatus.COMPLETED,
            started_at=now,
            completed_at=now - timedelta(seconds=5),
        )

    # Aggregate passed + failed > total fails validation
    with pytest.raises(ValidationError):
        ExecutionResult(
            test_run_id=uuid.uuid4(),
            overall_status=ExecutionStatus.COMPLETED,
            started_at=now,
            completed_at=now + timedelta(seconds=1),
            total_checks=2,
            passed_checks=2,
            failed_checks=1,
        )
