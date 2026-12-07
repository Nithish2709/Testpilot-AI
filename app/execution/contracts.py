"""Pydantic v2 execution contracts aligned with TestPilot AI ORM models and Stage 3/6 specs."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
import uuid
from pydantic import BaseModel, Field, field_validator, model_validator
from app.core.security import validate_target_url


class EngineType(str, Enum):
    """Supported execution engine identifiers matching DB SimulationTask / WorkflowExecution."""

    LOCUST = "locust"
    PLAYWRIGHT = "playwright"
    OTHER = "other"


class ExecutionStatus(str, Enum):
    """Standardized execution lifecycle states across engine runs and manager coordination."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StepStatus(str, Enum):
    """Functional check outcome states aligned with TestResult.status."""

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"
    ERROR = "error"


class EvidenceType(str, Enum):
    """Artifact categories aligned with Evidence.evidence_type."""

    SCREENSHOT = "screenshot"
    DOM_SNAPSHOT = "dom_snapshot"
    HTTP_TRACE = "http_trace"
    LOG_EXCERPT = "log_excerpt"
    METRICS_DUMP = "metrics_dump"
    OTHER = "other"


class WorkflowStepSpec(BaseModel):
    """Single deterministic action/assertion step within a workflow task."""

    step_order: int = Field(ge=1)
    action: str = Field(min_length=1, max_length=100)
    target: Optional[str] = Field(default=None, max_length=2048)
    method: Optional[str] = Field(default=None, max_length=16)
    payload: Optional[Dict[str, Any]] = None
    assertions: List[Dict[str, Any]] = Field(default_factory=list)
    timeout_ms: int = Field(default=30000, gt=0, le=300000)


class EngineTaskSpec(BaseModel):
    """Execution unit assigned to a specific engine for one persona and workflow version."""

    task_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    workflow_id: uuid.UUID
    version_id: Optional[uuid.UUID] = None
    persona_id: Optional[uuid.UUID] = None
    persona_name: Optional[str] = Field(default=None, max_length=100)
    engine_type: EngineType
    virtual_users: int = Field(default=1, ge=1, le=500)
    steps: List[WorkflowStepSpec] = Field(min_length=1)
    execution_parameters: Dict[str, Any] = Field(default_factory=dict)


class ExecutionRequest(BaseModel):
    """Coordinated execution request passed into ExecutionManager."""

    test_run_id: uuid.UUID
    project_id: uuid.UUID
    target_base_url: str = Field(min_length=8, max_length=2048)
    configuration_snapshot: Dict[str, Any] = Field(default_factory=dict)
    tasks: List[EngineTaskSpec] = Field(min_length=1)
    fail_fast: bool = False

    @field_validator("target_base_url")
    @classmethod
    def validate_safe_target_url(cls, value: str) -> str:
        return validate_target_url(value, resolve_dns=False)

    @model_validator(mode="after")
    def validate_snapshot_and_virtual_users(self) -> "ExecutionRequest":
        snap = self.configuration_snapshot or {}
        if "duration_seconds" in snap:
            dur = snap["duration_seconds"]
            if not isinstance(dur, int) or dur <= 0:
                raise ValueError("configuration_snapshot.duration_seconds must be a positive integer.")

        if "ramp_up_seconds" in snap:
            ramp = snap["ramp_up_seconds"]
            if not isinstance(ramp, int) or ramp < 0:
                raise ValueError("configuration_snapshot.ramp_up_seconds must be >= 0.")
            if "duration_seconds" in snap and ramp > snap["duration_seconds"]:
                raise ValueError("configuration_snapshot.ramp_up_seconds cannot exceed duration_seconds.")

        if "virtual_users" in snap:
            total_vu = snap["virtual_users"]
            if isinstance(total_vu, bool) or not isinstance(total_vu, int) or not (1 <= total_vu <= 500):
                raise ValueError("configuration_snapshot.virtual_users must be between 1 and 500.")
            allocated_vu = sum(t.virtual_users for t in self.tasks)
            if allocated_vu > total_vu:
                raise ValueError(
                    f"Allocated virtual users across tasks ({allocated_vu}) exceeds snapshot limit ({total_vu})."
                )
            if snap.get("strict_allocation") is True and allocated_vu != total_vu:
                raise ValueError(
                    f"Strict allocation mismatch: allocated virtual users ({allocated_vu}) must equal snapshot total ({total_vu})."
                )
        return self


class EvidenceRef(BaseModel):
    """Metadata pointer for captured execution artifacts (stored outside PostgreSQL)."""

    evidence_type: EvidenceType
    storage_path: str = Field(min_length=1)
    content_type: Optional[str] = Field(default=None, max_length=120)
    step_name: Optional[str] = Field(default=None, max_length=150)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class StepOutcome(BaseModel):
    """Granular check/assertion result aligned with TestResult persistence."""

    task_id: str
    execution_id: Optional[uuid.UUID] = None
    test_name: str = Field(min_length=1, max_length=150)
    status: StepStatus
    latency_ms: Optional[float] = Field(default=None, ge=0.0)
    http_status_code: Optional[int] = Field(default=None, ge=100, le=599)
    error_message: Optional[str] = None
    expected_value: Optional[Any] = None
    actual_value: Optional[Any] = None
    evidence: List[EvidenceRef] = Field(default_factory=list)
    executed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class MetricSample(BaseModel):
    """Time-series metric observation aligned with PerformanceMetric persistence."""

    metric_name: str = Field(min_length=1, max_length=100)
    metric_value: float
    unit: str = Field(min_length=1, max_length=30)
    labels: Dict[str, Any] = Field(default_factory=dict)
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class EngineHealthStatus(BaseModel):
    """Availability and readiness status reported by an ExecutionEngine."""

    engine_type: EngineType
    engine_name: str
    available: bool
    version: Optional[str] = None
    details: Dict[str, Any] = Field(default_factory=dict)


class EngineExecutionResult(BaseModel):
    """Standardized output produced by a single ExecutionEngine implementation."""

    engine_type: EngineType
    status: ExecutionStatus
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    step_outcomes: List[StepOutcome] = Field(default_factory=list)
    metrics: List[MetricSample] = Field(default_factory=list)
    evidence: List[EvidenceRef] = Field(default_factory=list)
    error_message: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_timestamps(self) -> "EngineExecutionResult":
        if self.started_at is not None and self.completed_at is not None:
            if self.completed_at < self.started_at:
                raise ValueError("completed_at cannot precede started_at.")
        return self


class ExecutionResult(BaseModel):
    """Aggregate multi-engine result produced by ExecutionManager."""

    test_run_id: uuid.UUID
    overall_status: ExecutionStatus
    started_at: datetime
    completed_at: datetime
    engines_used: List[EngineType] = Field(default_factory=list)
    engine_results: Dict[EngineType, EngineExecutionResult] = Field(default_factory=dict)
    total_checks: int = Field(default=0, ge=0)
    passed_checks: int = Field(default=0, ge=0)
    failed_checks: int = Field(default=0, ge=0)
    errors: List[Dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_timestamps_and_counts(self) -> "ExecutionResult":
        if self.completed_at < self.started_at:
            raise ValueError("completed_at cannot precede started_at.")
        if self.passed_checks + self.failed_checks > self.total_checks:
            raise ValueError("passed_checks + failed_checks cannot exceed total_checks.")
        return self
