"""Pydantic v2 execution contracts aligned with TestPilot AI ORM models and Stage 3/6 specs."""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Dict, List, Literal, Optional, Union
import uuid
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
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


class BrowserType(str, Enum):
    """Supported Playwright browser engines."""

    CHROMIUM = "chromium"
    FIREFOX = "firefox"
    WEBKIT = "webkit"


class BrowserAction(str, Enum):
    """Supported declarative Playwright browser workflow actions."""

    NAVIGATE = "navigate"
    CLICK = "click"
    FILL = "fill"
    SELECT = "select"
    CHECK = "check"
    UNCHECK = "uncheck"
    WAIT_FOR_ELEMENT = "wait_for_element"
    ASSERT_VISIBLE = "assert_visible"
    ASSERT_TEXT = "assert_text"
    SCREENSHOT = "screenshot"
    DOM_SNAPSHOT = "dom_snapshot"


class LocatorStrategy(str, Enum):
    """Supported Playwright element locator strategies."""

    CSS = "css"
    XPATH = "xpath"
    TEXT = "text"
    ROLE = "role"
    LABEL = "label"
    PLACEHOLDER = "placeholder"
    TEST_ID = "test_id"


class TextMatchMode(str, Enum):
    """Explicit text matching mode for browser assert_text assertions."""

    EXACT = "exact"
    PARTIAL = "partial"


_UNSAFE_BROWSER_CODE_PATTERN = re.compile(
    r"(?:^|\b)(?:javascript:|vbscript:|data:text/html|<script\b|eval\s*\(|exec\s*\(|Function\s*\(|__import__\s*\()",
    re.IGNORECASE,
)


class BrowserScreenshotConfig(BaseModel):
    """Optional screenshot capture settings attached to a browser step."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    full_page: bool = False
    image_format: Literal["png", "jpeg"] = "png"
    quality: Optional[int] = Field(default=None, ge=1, le=100)
    mask_selectors: List[str] = Field(default_factory=list, max_length=25)
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    capture_on_failure: bool = True

    @field_validator("mask_selectors")
    @classmethod
    def validate_mask_selectors(cls, values: List[str]) -> List[str]:
        cleaned_list: List[str] = []
        for item in values:
            sel = item.strip()
            if not sel:
                raise ValueError("Screenshot mask selector cannot be blank.")
            if _UNSAFE_BROWSER_CODE_PATTERN.search(sel):
                raise ValueError("Screenshot mask selector contains unsafe syntax.")
            cleaned_list.append(sel)
        return cleaned_list

    @field_validator("name")
    @classmethod
    def validate_safe_filename(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Screenshot name cannot be empty.")
        if any(sep in cleaned for sep in ("/", "\\", "..")) or "\x00" in cleaned:
            raise ValueError("Screenshot name cannot contain path separators or traversal sequences.")
        return cleaned

    @model_validator(mode="after")
    def validate_quality_for_format(self) -> "BrowserScreenshotConfig":
        if self.quality is not None and self.image_format != "jpeg":
            raise ValueError("Screenshot 'quality' is only supported when image_format is 'jpeg'.")
        return self


class DomSnapshotConfig(BaseModel):
    """Configuration for sanitized accessibility-oriented DOM snapshot capture."""

    model_config = ConfigDict(extra="forbid")

    max_depth: Optional[int] = Field(default=None, ge=1, le=64)
    sensitive_selectors: List[str] = Field(default_factory=list, max_length=25)
    sensitive_patterns: List[str] = Field(default_factory=list, max_length=25)

    @field_validator("sensitive_selectors")
    @classmethod
    def validate_sensitive_selectors(cls, values: List[str]) -> List[str]:
        cleaned: List[str] = []
        for item in values:
            sel = item.strip()
            if not sel:
                raise ValueError("Sensitive selector cannot be blank.")
            if _UNSAFE_BROWSER_CODE_PATTERN.search(sel):
                raise ValueError("Sensitive selector contains unsafe syntax.")
            cleaned.append(sel)
        return cleaned

    @field_validator("sensitive_patterns")
    @classmethod
    def validate_sensitive_patterns(cls, values: List[str]) -> List[str]:
        return [v for v in values if isinstance(v, str) and v != ""]


class BrowserStepSpec(BaseModel):
    """Strict declarative browser interaction/assertion step for Playwright workflows."""

    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(default_factory=lambda: str(uuid.uuid4()), min_length=1, max_length=100)
    step_order: int = Field(ge=1, le=1000)
    action: BrowserAction
    url: Optional[str] = Field(default=None, max_length=2048)
    locator_strategy: Optional[LocatorStrategy] = None
    locator_value: Optional[str] = Field(default=None, max_length=1024)
    input_value: Optional[str] = Field(default=None, max_length=4096)
    expected_value: Optional[str] = Field(default=None, max_length=2048)
    match_mode: Optional[TextMatchMode] = None
    timeout_ms: Optional[int] = Field(default=None, gt=0, le=300000)
    screenshot: Optional[BrowserScreenshotConfig] = None
    dom_snapshot: Optional[DomSnapshotConfig] = None

    @model_validator(mode="after")
    def validate_action_parameters_and_safety(self) -> "BrowserStepSpec":
        for field_name in ("url", "locator_value"):
            val = getattr(self, field_name)
            if val is not None and _UNSAFE_BROWSER_CODE_PATTERN.search(val):
                raise ValueError(
                    f"Browser step field '{field_name}' contains disallowed script or unsafe URI syntax."
                )

        if (self.locator_strategy is None) != (self.locator_value is None):
            raise ValueError("Both locator_strategy and locator_value must be provided together.")
        if self.locator_value is not None and not self.locator_value.strip():
            raise ValueError("locator_value cannot be blank whitespace.")

        locator_required_actions = {
            BrowserAction.CLICK,
            BrowserAction.FILL,
            BrowserAction.SELECT,
            BrowserAction.CHECK,
            BrowserAction.UNCHECK,
            BrowserAction.WAIT_FOR_ELEMENT,
            BrowserAction.ASSERT_VISIBLE,
            BrowserAction.ASSERT_TEXT,
        }

        if self.action == BrowserAction.NAVIGATE:
            if not self.url or not self.url.strip():
                raise ValueError("Browser action 'navigate' requires a non-empty 'url'.")
            cleaned_url = self.url.strip()
            if any(ch.isspace() for ch in cleaned_url):
                raise ValueError("Browser navigation 'url' cannot contain whitespace characters.")
            if cleaned_url.startswith("//"):
                raise ValueError("Protocol-relative navigation URLs ('//...') are not permitted.")
            self.url = cleaned_url
            if self.locator_strategy is not None or self.locator_value is not None:
                raise ValueError("Locator fields are not supported for browser action 'navigate'.")
        else:
            if self.url is not None:
                raise ValueError(f"Field 'url' is only supported for 'navigate' actions, not '{self.action.value}'.")

        if self.action in locator_required_actions:
            if self.locator_strategy is None or not self.locator_value or not self.locator_value.strip():
                raise ValueError(
                    f"Browser action '{self.action.value}' requires both locator_strategy and locator_value."
                )
        elif self.action in {BrowserAction.SCREENSHOT, BrowserAction.DOM_SNAPSHOT}:
            if self.locator_strategy is not None or self.locator_value is not None:
                raise ValueError(f"Locator fields are not supported for browser action '{self.action.value}'.")

        if self.action in {BrowserAction.FILL, BrowserAction.SELECT}:
            if self.input_value is None or self.input_value == "":
                raise ValueError(f"Browser action '{self.action.value}' requires a non-empty 'input_value'.")
        elif self.input_value is not None:
            raise ValueError(
                f"Field 'input_value' is only supported for 'fill' and 'select' actions, not '{self.action.value}'."
            )

        if self.action == BrowserAction.ASSERT_TEXT:
            if self.expected_value is None or not self.expected_value.strip():
                raise ValueError("Browser action 'assert_text' requires a non-empty 'expected_value'.")
            if self.match_mode is None:
                # Resolve default matching mode explicitly in configuration
                self.match_mode = TextMatchMode.EXACT
        else:
            if self.expected_value is not None:
                raise ValueError(
                    f"Field 'expected_value' is only supported for 'assert_text' actions, not '{self.action.value}'."
                )
            if self.match_mode is not None:
                raise ValueError(
                    f"Field 'match_mode' is only supported for 'assert_text' actions, not '{self.action.value}'."
                )

        if self.action != BrowserAction.DOM_SNAPSHOT and self.dom_snapshot is not None:
            raise ValueError(
                f"Field 'dom_snapshot' is only supported for 'dom_snapshot' actions, not '{self.action.value}'."
            )

        return self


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
    steps: List[Union[BrowserStepSpec, WorkflowStepSpec]] = Field(min_length=1)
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

    evidence_id: str = Field(default_factory=lambda: str(uuid.uuid4()), min_length=1, max_length=100)
    evidence_type: EvidenceType
    storage_path: str = Field(min_length=1, max_length=512)
    content_type: Optional[str] = Field(default=None, max_length=120)
    step_id: Optional[str] = Field(default=None, max_length=100)
    step_name: Optional[str] = Field(default=None, max_length=150)
    file_size_bytes: Optional[int] = Field(default=None, ge=0)
    captured_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("storage_path")
    @classmethod
    def validate_safe_relative_storage_path(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or "\x00" in cleaned or ".." in cleaned.split("/") or ".." in cleaned.split("\\"):
            raise ValueError("Evidence storage_path must not contain traversal or NUL sequences.")
        return cleaned


class StepOutcome(BaseModel):
    """Granular check/assertion result aligned with TestResult persistence."""

    task_id: str
    execution_id: Optional[uuid.UUID] = None
    step_id: Optional[str] = None
    step_order: Optional[int] = Field(default=None, ge=1)
    test_name: str = Field(min_length=1, max_length=150)
    status: StepStatus
    latency_ms: Optional[float] = Field(default=None, ge=0.0)
    http_status_code: Optional[int] = Field(default=None, ge=100, le=599)
    error_message: Optional[str] = None
    expected_value: Optional[Any] = None
    actual_value: Optional[Any] = None
    evidence: List[EvidenceRef] = Field(default_factory=list)
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    executed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def validate_step_timestamps(self) -> "StepOutcome":
        if self.started_at is not None and self.completed_at is not None:
            if self.completed_at < self.started_at:
                raise ValueError("StepOutcome completed_at cannot precede started_at.")
        return self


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
