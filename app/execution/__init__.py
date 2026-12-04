"""Foundational Execution Engine Architecture for TestPilot AI (Phase 1.1)."""

from app.execution.base import ExecutionEngine
from app.execution.contracts import (
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    EvidenceRef,
    EvidenceType,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    MetricSample,
    StepOutcome,
    StepStatus,
    WorkflowStepSpec,
)
from app.execution.exceptions import (
    EngineExecutionFailedError,
    EngineUnavailableError,
    ExecutionCancelledError,
    ExecutionError,
    InvalidExecutionConfigError,
    UnknownEngineError,
)
from app.execution.locust_engine import LocustExecutionEngine, LocustRunPlan, register_locust_engine
from app.execution.manager import ExecutionManager

__all__ = [
    "ExecutionEngine",
    "ExecutionManager",
    "LocustExecutionEngine",
    "LocustRunPlan",
    "register_locust_engine",
    "EngineType",
    "ExecutionStatus",
    "StepStatus",
    "EvidenceType",
    "WorkflowStepSpec",
    "EngineTaskSpec",
    "ExecutionRequest",
    "EvidenceRef",
    "StepOutcome",
    "MetricSample",
    "EngineHealthStatus",
    "EngineExecutionResult",
    "ExecutionResult",
    "ExecutionError",
    "UnknownEngineError",
    "EngineUnavailableError",
    "InvalidExecutionConfigError",
    "EngineExecutionFailedError",
    "ExecutionCancelledError",
]
