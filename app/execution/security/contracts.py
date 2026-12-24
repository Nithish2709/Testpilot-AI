"""Typed Pydantic v2 contracts for the Phase 5.4 security check framework."""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Dict, List, Optional
import uuid
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.services.evidence_service import sanitize_text_secrets

_CHECK_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.\-]{1,100}$")
_VERSION_PATTERN = re.compile(r"^\d+\.\d+(\.\d+)?$")
_MAX_DESCRIPTION_LEN = 2000
_MAX_ERROR_MESSAGE_LEN = 1000
_SECRET_KV_RE = re.compile(
    r"(?i)\b(password|passwd|secret|token|api_key|apikey|access_key|cookie|credential|session_id)\s*([=:])\s*(['\"]?)([^\s,;'\"]+)\3"
)


def redact_security_text(value: str) -> str:
    """Apply existing secret redaction plus key=value / key:value credential masking."""
    masked = sanitize_text_secrets(value)
    return _SECRET_KV_RE.sub(r"\1\2[REDACTED]", masked)


class SecurityCheckCategory(str, Enum):
    """Supported security assessment categories (aligned with Phase 5.3)."""

    AUTHENTICATION = "authentication"
    AUTHORIZATION = "authorization"
    SQL_INJECTION = "sql_injection"
    XSS = "xss"
    API_SECURITY = "api_security"
    CSRF = "csrf"
    BUSINESS_LOGIC = "business_logic"
    RATE_LIMITING = "rate_limiting"
    MISCONFIGURATION = "misconfiguration"


class SecurityCheckStatus(str, Enum):
    """Normalized execution outcome status for an individual security check."""

    PASSED = "passed"
    FAILED = "failed"
    INCONCLUSIVE = "inconclusive"
    ERROR = "error"
    SKIPPED = "skipped"
    REQUIRES_HUMAN_VERIFICATION = "requires_human_verification"


class SecurityCheckSeverity(str, Enum):
    """Risk severity classification for normalized check findings."""

    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class SecurityCheckConfidence(str, Enum):
    """Evidence confidence level (inconclusive results must never claim 'confirmed')."""

    TENTATIVE = "tentative"
    FIRM = "firm"
    CONFIRMED = "confirmed"


class SecurityCheckRiskLevel(str, Enum):
    """Operational risk level of executing the check."""

    PASSIVE = "passive"
    LOW_IMPACT = "low_impact"
    ACTIVE_SAFE = "active_safe"


class SecurityCheckMode(str, Enum):
    """Whether the check is passive (read-only inspection) or active (bounded probes)."""

    PASSIVE = "passive"
    ACTIVE = "active"


class SecurityCheckCapability(str, Enum):
    """Explicit runtime capabilities declared by a security check."""

    HTTP_READONLY = "http_readonly"
    HTTP_SAFE_PROBE = "http_safe_probe"
    HEADER_INSPECTION = "header_inspection"
    BROWSER_DOM = "browser_dom"


def _sanitize_mapping(data: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively redact secrets from string values inside metadata mappings."""
    cleaned: Dict[str, Any] = {}
    for key, value in (data or {}).items():
        if isinstance(value, str):
            cleaned[str(key)] = redact_security_text(value)
        elif isinstance(value, dict):
            cleaned[str(key)] = _sanitize_mapping(value)
        elif isinstance(value, list):
            cleaned[str(key)] = [
                redact_security_text(item) if isinstance(item, str) else item for item in value
            ]
        else:
            cleaned[str(key)] = value
    return cleaned


class SecurityEvidenceReference(BaseModel):
    """Safe reference to captured evidence without raw secrets or absolute filesystem paths."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: Optional[uuid.UUID] = None
    evidence_type: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=500)
    step_id: Optional[str] = Field(default=None, max_length=128)
    storage_ref: Optional[str] = Field(default=None, max_length=512)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("description")
    @classmethod
    def redact_description(cls, value: str) -> str:
        return redact_security_text(value)

    @field_validator("storage_ref")
    @classmethod
    def reject_unsafe_storage_ref(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if ".." in value or value.startswith("/") or "\\" in value or ":" in value.split("/")[0]:
            raise ValueError("storage_ref must be a safe relative identifier.")
        return value

    @field_validator("metadata")
    @classmethod
    def redact_metadata(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        return _sanitize_mapping(value)


class SecurityCheckSpec(BaseModel):
    """Static, declarative metadata describing an explicitly registered security check."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    check_id: str = Field(min_length=2, max_length=101)
    category: SecurityCheckCategory
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(min_length=2, max_length=1000)
    version: str = Field(default="1.0.0")
    required_permissions: List[str] = Field(default_factory=list)
    risk_classification: SecurityCheckRiskLevel = SecurityCheckRiskLevel.PASSIVE
    timeout_seconds: float = Field(default=30.0, gt=0.0, le=300.0)
    request_budget: int = Field(default=10, ge=0, le=1000)
    requires_human_verification: bool = False
    mode: SecurityCheckMode = SecurityCheckMode.PASSIVE
    capabilities: List[SecurityCheckCapability] = Field(
        default_factory=lambda: [SecurityCheckCapability.HTTP_READONLY]
    )
    allow_destructive: bool = False

    @field_validator("check_id")
    @classmethod
    def validate_check_id(cls, value: str) -> str:
        norm = value.strip().lower()
        if not _CHECK_ID_PATTERN.match(norm):
            raise ValueError("check_id must contain only lowercase alphanumeric chars, '.', '_', or '-'.")
        return norm

    @field_validator("version")
    @classmethod
    def validate_version(cls, value: str) -> str:
        v = value.strip()
        if not _VERSION_PATTERN.match(v):
            raise ValueError("version must follow semantic format 'MAJOR.MINOR' or 'MAJOR.MINOR.PATCH'.")
        return v


class SecurityCheckContext(BaseModel):
    """
    Validated, least-privilege context passed to a security check at runtime.

    Never carries raw credentials, database sessions, or unrestricted HTTP clients.
    """

    model_config = ConfigDict(extra="forbid")

    assessment_id: uuid.UUID
    test_run_id: uuid.UUID
    project_id: uuid.UUID
    authorization_id: uuid.UUID
    target_base_url: str = Field(min_length=1, max_length=2048)
    environment: str = Field(default="staging", max_length=32)
    allowed_domains: List[str] = Field(min_length=1, max_length=50)
    allowed_ports: List[int] = Field(min_length=1, max_length=20)
    allowed_path_prefixes: List[str] = Field(min_length=1, max_length=100)
    max_rps: int = Field(default=5, ge=1, le=50)
    max_concurrency: int = Field(default=2, ge=1, le=10)
    allow_destructive: bool = False
    granted_permissions: List[str] = Field(default_factory=list)
    supported_capabilities: List[SecurityCheckCapability] = Field(
        default_factory=lambda: [
            SecurityCheckCapability.HTTP_READONLY,
            SecurityCheckCapability.HTTP_SAFE_PROBE,
            SecurityCheckCapability.HEADER_INSPECTION,
        ]
    )
    check_config: Dict[str, Any] = Field(default_factory=dict)
    correlation_id: Optional[str] = Field(default=None, max_length=128)


class SecurityCheckRequest(BaseModel):
    """Request submitted to SecurityExecutionManager for an authorized assessment."""

    model_config = ConfigDict(extra="forbid")

    context: SecurityCheckContext
    check_ids: Optional[List[str]] = Field(default=None, min_length=1)
    categories: Optional[List[SecurityCheckCategory]] = Field(default=None, min_length=1)
    per_check_config: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    max_concurrency: Optional[int] = Field(default=None, ge=1, le=10)
    global_request_budget: int = Field(default=100, ge=0, le=5000)
    fail_fast: bool = False


class SecurityCheckResult(BaseModel):
    """
    Normalized result produced by every security check execution.

    Does not create or require a SecurityFinding database model.
    Inconclusive outcomes must never claim confirmed vulnerability status.
    """

    model_config = ConfigDict(extra="forbid")

    check_id: str = Field(min_length=2, max_length=101)
    check_version: str = Field(default="1.0.0")
    category: SecurityCheckCategory
    status: SecurityCheckStatus
    severity: Optional[SecurityCheckSeverity] = None
    confidence: Optional[SecurityCheckConfidence] = None
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=_MAX_DESCRIPTION_LEN)
    evidence_references: List[SecurityEvidenceReference] = Field(default_factory=list)
    started_at: datetime
    completed_at: datetime
    duration_ms: float = Field(ge=0.0)
    requests_used: int = Field(default=0, ge=0)
    requires_human_verification: bool = False
    error_category: Optional[str] = Field(default=None, max_length=128)
    error_message: Optional[str] = Field(default=None, max_length=_MAX_ERROR_MESSAGE_LEN)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("title", "description")
    @classmethod
    def sanitize_text_fields(cls, value: str) -> str:
        return redact_security_text(value)

    @field_validator("error_message")
    @classmethod
    def sanitize_error_message(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return redact_security_text(value)[:_MAX_ERROR_MESSAGE_LEN]

    @field_validator("metadata")
    @classmethod
    def sanitize_metadata(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        return _sanitize_mapping(value)


class SecurityCheckExecutionSummary(BaseModel):
    """Aggregated summary returned by SecurityExecutionManager."""

    model_config = ConfigDict(extra="forbid")

    assessment_id: uuid.UUID
    test_run_id: uuid.UUID
    status: str  # completed | partial | failed | cancelled
    started_at: datetime
    completed_at: datetime
    duration_ms: float = Field(ge=0.0)
    total_checks: int = Field(ge=0)
    passed_count: int = Field(default=0, ge=0)
    failed_count: int = Field(default=0, ge=0)
    inconclusive_count: int = Field(default=0, ge=0)
    error_count: int = Field(default=0, ge=0)
    skipped_count: int = Field(default=0, ge=0)
    human_verification_count: int = Field(default=0, ge=0)
    total_requests_used: int = Field(default=0, ge=0)
    results: List[SecurityCheckResult] = Field(default_factory=list)
    errors: List[Dict[str, str]] = Field(default_factory=list)


def normalize_security_check_result(
    result: SecurityCheckResult,
    *,
    spec: SecurityCheckSpec,
    requests_used: Optional[int] = None,
) -> SecurityCheckResult:
    """
    Enforce invariant normalization rules on any check outcome:
    - Authoritative check_id, version, and category come from the registered spec.
    - Secret redaction is applied to title, description, error_message, and metadata.
    - Inconclusive outcomes can never claim 'confirmed' confidence.
    - Spec-level requires_human_verification is preserved.
    """
    confidence = result.confidence
    if result.status == SecurityCheckStatus.INCONCLUSIVE and confidence == SecurityCheckConfidence.CONFIRMED:
        confidence = SecurityCheckConfidence.TENTATIVE

    severity = result.severity
    if result.status in (SecurityCheckStatus.PASSED, SecurityCheckStatus.SKIPPED):
        severity = None

    started = result.started_at
    completed = result.completed_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=timezone.utc)
    duration_ms = max(0.0, (completed - started).total_seconds() * 1000.0)

    return SecurityCheckResult(
        check_id=spec.check_id,
        check_version=spec.version,
        category=spec.category,
        status=result.status,
        severity=severity,
        confidence=confidence,
        title=redact_security_text(result.title)[:200],
        description=redact_security_text(result.description)[:_MAX_DESCRIPTION_LEN],
        evidence_references=list(result.evidence_references),
        started_at=started,
        completed_at=completed,
        duration_ms=duration_ms,
        requests_used=result.requests_used if requests_used is None else max(0, requests_used),
        requires_human_verification=bool(
            result.requires_human_verification
            or spec.requires_human_verification
            or result.status == SecurityCheckStatus.REQUIRES_HUMAN_VERIFICATION
        ),
        error_category=result.error_category,
        error_message=(
            redact_security_text(result.error_message)[:_MAX_ERROR_MESSAGE_LEN]
            if result.error_message
            else None
        ),
        metadata=_sanitize_mapping(result.metadata),
    )
