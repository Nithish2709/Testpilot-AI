"""Abstract execution engine contract for TestPilot AI (Phase 1.1)."""

from abc import ABC, abstractmethod
from typing import Any, Dict, List
import uuid
from app.execution.contracts import (
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
)


class ExecutionEngine(ABC):
    """
    Replaceable interface implemented independently by Locust, Playwright, and custom engines.

    The Test Orchestration and ExecutionManager layers depend solely on this abstraction,
    keeping engine-specific internals decoupled from scheduling and persistence.
    """

    @property
    @abstractmethod
    def engine_type(self) -> EngineType:
        """Canonical engine identifier (e.g., locust, playwright)."""

    @property
    @abstractmethod
    def engine_name(self) -> str:
        """Human-readable engine adapter name."""

    @abstractmethod
    def health_check(self) -> EngineHealthStatus:
        """Report whether the engine and its runtime dependencies are available."""

    @abstractmethod
    def validate_configuration(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> None:
        """
        Validate engine-specific configuration and task definitions prior to execution.

        Implementations should raise InvalidExecutionConfigError on invalid inputs.
        """

    @abstractmethod
    def execute(
        self,
        test_run_id: uuid.UUID,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> EngineExecutionResult:
        """Execute all assigned tasks against the target application and return standardized results."""

    def cancel(self, test_run_id: uuid.UUID) -> bool:
        """Optional hook to cancel an in-flight execution for a given test run."""
        return False
