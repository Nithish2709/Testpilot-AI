"""Foundational Execution Engine Architecture for TestPilot AI (Phase 1.1)."""

from app.execution.base import ExecutionEngine
from app.execution.contracts import (
    BrowserAction,
    BrowserScreenshotConfig,
    BrowserStepSpec,
    BrowserType,
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    EvidenceRef,
    EvidenceType,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
    LocatorStrategy,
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
from app.execution.playwright_engine import (
    PlaywrightExecutionEngine,
    PlaywrightRunPlan,
    register_playwright_engine,
)

__all__ = [
    "ExecutionEngine",
    "ExecutionManager",
    "LocustExecutionEngine",
    "LocustRunPlan",
    "register_locust_engine",
    "PlaywrightExecutionEngine",
    "PlaywrightRunPlan",
    "register_playwright_engine",
    "BrowserType",
    "BrowserAction",
    "LocatorStrategy",
    "BrowserScreenshotConfig",
    "BrowserStepSpec",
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
