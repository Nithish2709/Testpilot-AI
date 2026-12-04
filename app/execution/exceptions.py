"""Foundational execution exceptions for TestPilot AI engines and coordinator."""

from typing import Optional


class ExecutionError(Exception):
    """Base exception for execution engine and orchestration errors."""

    error_code: str = "EXECUTION_ERROR"

    def __init__(
        self,
        message: str,
        engine_type: Optional[str] = None,
        error_code: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.engine_type = engine_type
        if error_code:
            self.error_code = error_code


class UnknownEngineError(ExecutionError):
    """Raised when an execution request targets an unregistered engine type."""

    error_code = "UNKNOWN_EXECUTION_ENGINE"


class EngineUnavailableError(ExecutionError):
    """Raised when a registered engine fails availability or health checks."""

    error_code = "EXECUTION_ENGINE_UNAVAILABLE"


class InvalidExecutionConfigError(ExecutionError):
    """Raised when an execution request or task configuration fails validation."""

    error_code = "INVALID_EXECUTION_CONFIG"


class EngineExecutionFailedError(ExecutionError):
    """Raised when an execution engine encounters an unrecoverable runtime failure."""

    error_code = "ENGINE_EXECUTION_FAILED"


class ExecutionCancelledError(ExecutionError):
    """Raised when execution is aborted due to run cancellation."""

    error_code = "EXECUTION_CANCELLED"
