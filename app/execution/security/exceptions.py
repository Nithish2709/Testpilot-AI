"""Exceptions for the TestPilot AI security check framework (Phase 5.4)."""

from typing import Optional
from app.execution.exceptions import ExecutionError


class SecurityCheckError(ExecutionError):
    """Base exception for security check framework errors."""

    error_code: str = "SECURITY_CHECK_ERROR"

    def __init__(
        self,
        message: str,
        check_id: Optional[str] = None,
        error_code: Optional[str] = None,
    ) -> None:
        super().__init__(message, engine_type="security", error_code=error_code)
        self.check_id = check_id


class DuplicateSecurityCheckError(SecurityCheckError):
    """Raised when attempting to register a check_id that is already registered."""

    error_code = "DUPLICATE_SECURITY_CHECK"


class UnknownSecurityCheckError(SecurityCheckError):
    """Raised when requesting a check_id that is not explicitly registered."""

    error_code = "UNKNOWN_SECURITY_CHECK"


class UnsupportedSecurityCheckError(SecurityCheckError):
    """Raised when a check requires capabilities or permissions disallowed by context."""

    error_code = "UNSUPPORTED_SECURITY_CHECK"


class SecurityCheckConfigError(SecurityCheckError):
    """Raised when a check's configuration fails validation."""

    error_code = "INVALID_SECURITY_CHECK_CONFIG"


class SecurityCheckTimeoutError(SecurityCheckError):
    """Raised when a security check exceeds its configured timeout."""

    error_code = "SECURITY_CHECK_TIMEOUT"


class SecurityCheckCancelledError(SecurityCheckError):
    """Raised when a security check is aborted due to cancellation."""

    error_code = "SECURITY_CHECK_CANCELLED"


class SecurityBudgetExhaustedError(SecurityCheckError):
    """Raised when a check or assessment exceeds its request budget."""

    error_code = "SECURITY_REQUEST_BUDGET_EXHAUSTED"


class SecurityAuthorizationDeniedError(SecurityCheckError):
    """Raised when TargetAuthorization validation rejects execution or a request."""

    error_code = "SECURITY_AUTHORIZATION_DENIED"


class SecurityHttpSafetyError(SecurityCheckError):
    """Raised when an outbound HTTP request violates safety constraints."""

    error_code = "SECURITY_HTTP_SAFETY_VIOLATION"
