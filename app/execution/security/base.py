"""Provider-independent abstract interface for TestPilot AI security checks (Phase 5.4)."""

from abc import ABC, abstractmethod
import threading
from typing import Any, Dict
import uuid
from app.execution.security.contracts import (
    SecurityCheckContext,
    SecurityCheckResult,
    SecurityCheckSpec,
    normalize_security_check_result,
)
from app.execution.security.http_client import SafeSecurityHttpClient


class SecurityCheck(ABC):
    """
    Base interface implemented by future security checks.

    Checks MUST be stateless across runs, explicitly registered in SecurityCheckRegistry,
    and rely solely on the validated SecurityCheckContext and SafeSecurityHttpClient.
    """

    @property
    @abstractmethod
    def spec(self) -> SecurityCheckSpec:
        """Return immutable static metadata describing this check."""

    def validate_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Validate per-check configuration prior to execution.

        Override to reject invalid or unsupported keys with SecurityCheckConfigError.
        """
        return dict(config or {})

    @abstractmethod
    def execute(
        self,
        context: SecurityCheckContext,
        http_client: SafeSecurityHttpClient,
        cancel_event: threading.Event,
    ) -> SecurityCheckResult:
        """Execute the check strictly through the provided safety-enforced HTTP client."""

    def cancel(self, assessment_id: uuid.UUID) -> bool:
        """Optional hook to interrupt check-internal resources for an assessment."""
        return False

    def normalize_result(
        self,
        result: SecurityCheckResult,
        *,
        requests_used: int = 0,
    ) -> SecurityCheckResult:
        """Normalize outcome metadata, confidence invariants, and secret redaction."""
        return normalize_security_check_result(
            result,
            spec=self.spec,
            requests_used=requests_used,
        )
