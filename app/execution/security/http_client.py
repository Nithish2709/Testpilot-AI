"""
Restricted, safety-enforced HTTP client abstraction for security checks (Phase 5.4).

Every outbound request and redirect hop MUST pass through the injected authorization
validator (typically backed by TargetAuthorizationService.validate_outbound_request).

Checks never receive unrestricted httpx.Client instances, raw credentials, or unredacted
sensitive headers.

Known architectural limitation (inherited from Phases 3.5 & 5.2):
Application-layer URL and DNS checks alone cannot fully prevent DNS rebinding or
kernel-level egress bypasses. Production deployments MUST place security workers behind
a restricted network egress proxy / firewall policy blocking RFC 1918, loopback,
link-local, and cloud metadata IPs.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import threading
import time
from typing import Callable, Dict, List, Optional
from urllib.parse import urljoin
import uuid
from app.core.exceptions import (
    AuthorizationError,
    RateLimitError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.execution.security.exceptions import (
    SecurityAuthorizationDeniedError,
    SecurityBudgetExhaustedError,
    SecurityCheckCancelledError,
    SecurityHttpSafetyError,
)
from app.execution.security.contracts import redact_security_text
from app.services.target_authorization_service import (
    MAX_SECURITY_REQUEST_BYTES,
    MAX_SECURITY_REQUEST_TIMEOUT_SECONDS,
)

DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_RESPONSE_BYTES = 1 * 1024 * 1024  # 1 MiB
_DESTRUCTIVE_METHODS = frozenset({"DELETE"})
_SENSITIVE_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"})

# Callback signature: (url, is_redirect, authorization_id, project_id) -> None (raises on denial)
OutboundAuthValidator = Callable[[str, bool, uuid.UUID, uuid.UUID], None]


@dataclass(frozen=True)
class RawTransportResponse:
    """Internal low-level response returned by a SecurityHttpTransport adapter."""

    status_code: int
    headers: Dict[str, str] = field(default_factory=dict)
    body: bytes = b""


@dataclass(frozen=True)
class SafeHttpResponse:
    """Sanitized, size-bounded HTTP response exposed to security checks."""

    status_code: int
    final_url: str
    headers: Dict[str, str]
    body_preview: str
    content_length: int
    redirect_chain: List[str]
    elapsed_ms: float


class SecurityHttpTransport(ABC):
    """
    Minimal transport interface called only after SafeSecurityHttpClient validates
    authorization, SSRF scope, method safety, size caps, rate limits, and budget.
    """

    @abstractmethod
    def send(
        self,
        *,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        timeout_seconds: float,
    ) -> RawTransportResponse:
        """Perform a single non-redirect-following HTTP request."""


def _redact_headers(headers: Dict[str, str]) -> Dict[str, str]:
    sanitized: Dict[str, str] = {}
    for k, v in (headers or {}).items():
        if k.lower() in _SENSITIVE_HEADERS:
            sanitized[k] = "[REDACTED]"
        else:
            sanitized[k] = redact_security_text(str(v))
    return sanitized


class SafeSecurityHttpClient:
    """
    Safety-enforced HTTP facade injected into security checks.

    Guarantees enforced on every request and every redirect hop:
    - Cancellation check before sending
    - Destructive method blocking when allow_destructive=False
    - Per-check and global request-budget accounting (thread-safe)
    - Request payload size cap (MAX_SECURITY_REQUEST_BYTES)
    - Timeout cap (MAX_SECURITY_REQUEST_TIMEOUT_SECONDS)
    - Outbound authorization / origin / port / path / SSRF / RPS check via auth_validator
    - Manual redirect following with re-validation of every redirect target
    - Response header redaction and bounded, sanitized body preview
    """

    def __init__(
        self,
        *,
        authorization_id: uuid.UUID,
        project_id: uuid.UUID,
        auth_validator: OutboundAuthValidator,
        transport: SecurityHttpTransport,
        request_budget: int = 10,
        global_budget: Optional["SharedRequestBudget"] = None,
        allow_destructive: bool = False,
        cancel_event: Optional[threading.Event] = None,
        max_request_bytes: int = MAX_SECURITY_REQUEST_BYTES,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        default_timeout_seconds: float = 10.0,
        check_id: Optional[str] = None,
    ) -> None:
        self._authorization_id = authorization_id
        self._project_id = project_id
        self._auth_validator = auth_validator
        self._transport = transport
        self._request_budget = max(0, int(request_budget))
        self._global_budget = global_budget
        self._allow_destructive = bool(allow_destructive)
        self._cancel_event = cancel_event or threading.Event()
        self._max_request_bytes = min(int(max_request_bytes), MAX_SECURITY_REQUEST_BYTES)
        self._max_response_bytes = max(1, int(max_response_bytes))
        self._max_redirects = max(0, int(max_redirects))
        self._default_timeout = min(max(0.1, float(default_timeout_seconds)), MAX_SECURITY_REQUEST_TIMEOUT_SECONDS)
        self._check_id = check_id
        self._lock = threading.Lock()
        self._requests_used = 0

    @property
    def requests_used(self) -> int:
        with self._lock:
            return self._requests_used

    @property
    def remaining_budget(self) -> int:
        with self._lock:
            return max(0, self._request_budget - self._requests_used)

    def _consume_budget(self) -> None:
        with self._lock:
            if self._requests_used >= self._request_budget:
                raise SecurityBudgetExhaustedError(
                    f"Per-check request budget ({self._request_budget}) exhausted.",
                    check_id=self._check_id,
                )
            if self._global_budget is not None:
                self._global_budget.consume(check_id=self._check_id)
            self._requests_used += 1

    def _check_cancelled(self) -> None:
        if self._cancel_event.is_set():
            raise SecurityCheckCancelledError(
                "Security check execution was cancelled.",
                check_id=self._check_id,
            )

    def _validate_url(self, url: str, *, is_redirect: bool) -> None:
        try:
            self._auth_validator(url, is_redirect, self._authorization_id, self._project_id)
        except AuthorizationError as exc:
            raise SecurityAuthorizationDeniedError(
                exc.message,
                check_id=self._check_id,
                error_code=exc.code,
            ) from exc
        except RateLimitError as exc:
            raise SecurityHttpSafetyError(
                f"Authorization rate limit exceeded (retry after {exc.retry_after}s).",
                check_id=self._check_id,
                error_code="SECURITY_RATE_LIMIT_EXCEEDED",
            ) from exc
        except (ValidationDomainError, ServiceUnavailableError) as exc:
            raise SecurityHttpSafetyError(
                exc.message,
                check_id=self._check_id,
                error_code=exc.code,
            ) from exc
        except SecurityHttpSafetyError:
            raise
        except SecurityAuthorizationDeniedError:
            raise
        except Exception as exc:
            raise SecurityAuthorizationDeniedError(
                f"Outbound authorization validation failed: {type(exc).__name__}",
                check_id=self._check_id,
            ) from exc

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        body: Optional[bytes] = None,
        timeout_seconds: Optional[float] = None,
        follow_redirects: bool = True,
    ) -> SafeHttpResponse:
        norm_method = method.strip().upper()
        if not norm_method:
            raise SecurityHttpSafetyError("HTTP method must not be empty.", check_id=self._check_id)
        if norm_method in _DESTRUCTIVE_METHODS and not self._allow_destructive:
            raise SecurityHttpSafetyError(
                f"HTTP method '{norm_method}' is blocked because destructive operations are not authorized.",
                check_id=self._check_id,
                error_code="DESTRUCTIVE_METHOD_BLOCKED",
            )
        if body is not None and len(body) > self._max_request_bytes:
            raise SecurityHttpSafetyError(
                f"Request body ({len(body)} bytes) exceeds limit ({self._max_request_bytes} bytes).",
                check_id=self._check_id,
                error_code="REQUEST_TOO_LARGE",
            )

        eff_timeout = self._default_timeout if timeout_seconds is None else float(timeout_seconds)
        eff_timeout = min(max(0.1, eff_timeout), MAX_SECURITY_REQUEST_TIMEOUT_SECONDS)

        current_url = url
        redirect_chain: List[str] = []
        started = time.monotonic()

        for hop in range(self._max_redirects + 1):
            self._check_cancelled()
            self._validate_url(current_url, is_redirect=(hop > 0))
            self._consume_budget()

            raw = self._transport.send(
                method=norm_method if hop == 0 else "GET",
                url=current_url,
                headers=dict(headers or {}),
                body=body if hop == 0 else None,
                timeout_seconds=eff_timeout,
            )

            location = None
            for k, v in (raw.headers or {}).items():
                if k.lower() == "location":
                    location = v
                    break

            if follow_redirects and raw.status_code in (301, 302, 303, 307, 308) and location:
                if hop >= self._max_redirects:
                    raise SecurityHttpSafetyError(
                        f"Maximum redirect count ({self._max_redirects}) exceeded.",
                        check_id=self._check_id,
                        error_code="TOO_MANY_REDIRECTS",
                    )
                next_url = urljoin(current_url, location)
                redirect_chain.append(next_url)
                current_url = next_url
                continue

            bounded_body = (raw.body or b"")[: self._max_response_bytes]
            preview_text = redact_security_text(bounded_body.decode("utf-8", errors="replace"))
            elapsed_ms = max(0.0, (time.monotonic() - started) * 1000.0)
            return SafeHttpResponse(
                status_code=raw.status_code,
                final_url=current_url,
                headers=_redact_headers(raw.headers),
                body_preview=preview_text,
                content_length=len(raw.body or b""),
                redirect_chain=redirect_chain,
                elapsed_ms=elapsed_ms,
            )

        raise SecurityHttpSafetyError("Redirect loop detected.", check_id=self._check_id)

    def get(self, url: str, **kwargs) -> SafeHttpResponse:
        return self.request("GET", url, **kwargs)

    def head(self, url: str, **kwargs) -> SafeHttpResponse:
        return self.request("HEAD", url, **kwargs)

    def options(self, url: str, **kwargs) -> SafeHttpResponse:
        return self.request("OPTIONS", url, **kwargs)


class SharedRequestBudget:
    """Thread-safe assessment-wide request budget shared across concurrent checks."""

    def __init__(self, limit: int) -> None:
        self._limit = max(0, int(limit))
        self._used = 0
        self._lock = threading.Lock()

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def remaining(self) -> int:
        with self._lock:
            return max(0, self._limit - self._used)

    def consume(self, *, check_id: Optional[str] = None) -> None:
        with self._lock:
            if self._used >= self._limit:
                raise SecurityBudgetExhaustedError(
                    f"Global assessment request budget ({self._limit}) exhausted.",
                    check_id=check_id,
                )
            self._used += 1
