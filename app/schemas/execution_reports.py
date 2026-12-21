"""Workflow, WorkflowVersion, TestConfiguration, TestRun, Results, Reports, and AI Health schemas."""

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
import uuid
from pydantic import BaseModel, ConfigDict, Field, model_validator


# --- Workflows ---

class WorkflowCreate(BaseModel):
    workflow_name: str = Field(min_length=2, max_length=150)
    description: Optional[str] = Field(default=None, max_length=4000)
    steps: List[Dict[str, Any]] = Field(min_length=1)
    requirement_ids: List[uuid.UUID] = Field(default_factory=list)
    persona_ids: List[uuid.UUID] = Field(default_factory=list)
    changelog: Optional[str] = Field(default="Initial version", max_length=1000)
    is_ai_generated: bool = False


class WorkflowReviewRequest(BaseModel):
    version_id: Optional[uuid.UUID] = None
    review_notes: Optional[str] = Field(default=None, max_length=1000)


class WorkflowVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version_id: uuid.UUID
    workflow_id: uuid.UUID
    version_number: int
    steps: Any
    changelog: Optional[str] = None
    status: str
    created_at: datetime


class WorkflowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    workflow_id: uuid.UUID
    project_id: uuid.UUID
    workflow_name: str
    description: Optional[str] = None
    steps: Any
    created_at: datetime
    updated_at: datetime
    latest_version: Optional[WorkflowVersionOut] = None


# --- Test Configurations ---

class TestConfigurationCreate(BaseModel):
    config_name: str = Field(min_length=2, max_length=120)
    virtual_users: int = Field(ge=1, le=500)
    duration_seconds: int = Field(gt=0, le=86400)
    test_type: Literal["functional", "load", "stress", "spike", "soak", "combined"] = "load"
    ramp_up_seconds: int = Field(default=0, ge=0, le=86400)

    @model_validator(mode="after")
    def validate_ramp_up_and_combination(self) -> "TestConfigurationCreate":
        if self.ramp_up_seconds > self.duration_seconds:
            raise ValueError("ramp_up_seconds cannot exceed duration_seconds.")
        if self.test_type == "functional" and self.virtual_users > 25:
            raise ValueError("functional test_type is limited to <= 25 virtual_users; use load/stress/combined for higher concurrency.")
        return self


class TestConfigurationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    config_id: uuid.UUID
    project_id: uuid.UUID
    config_name: str
    virtual_users: int
    duration_seconds: int
    test_type: str
    ramp_up_seconds: int
    created_at: datetime
    updated_at: datetime


# --- Test Runs & Results ---

class TestRunCreate(BaseModel):
    project_id: uuid.UUID
    config_id: uuid.UUID


class TestRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    test_run_id: uuid.UUID
    project_id: uuid.UUID
    config_id: uuid.UUID
    configuration_snapshot: Dict[str, Any]
    status: str
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    created_at: datetime


class TestResultOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    result_id: uuid.UUID
    test_run_id: uuid.UUID
    task_id: Optional[uuid.UUID] = None
    execution_id: Optional[uuid.UUID] = None
    test_name: str
    status: str
    error_message: Optional[str] = None
    expected_value: Optional[Any] = None
    actual_value: Optional[Any] = None
    executed_at: datetime


class DefectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    defect_id: uuid.UUID
    test_run_id: uuid.UUID
    result_id: Optional[uuid.UUID] = None
    title: str
    description: str
    severity: str
    status: str
    created_at: datetime


class PerformanceMetricOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    metric_id: uuid.UUID
    test_run_id: uuid.UUID
    metric_name: str
    metric_value: float
    unit: str
    labels: Optional[Dict[str, Any]] = None
    recorded_at: datetime


class TestRunResultsOut(BaseModel):
    test_run: TestRunOut
    results: List[TestResultOut]
    defects: List[DefectOut]
    metrics: List[PerformanceMetricOut]


# --- Reports ---

from app.schemas.analytics import (
    BottleneckAnalysisOut,
    BottleneckThresholds,
    EndpointAnalyticsItemOut,
    ExecutionComparisonOut,
    ExecutionSummaryAnalyticsOut,
    RegressionFindingOut,
    RegressionThresholds,
    WorkflowAnalyticsItemOut,
)


class ReportCreateRequest(BaseModel):
    report_type: Literal["html", "pdf", "json", "summary"] = "html"
    baseline_run_id: Optional[uuid.UUID] = None
    bottleneck_thresholds: Optional[BottleneckThresholds] = None
    regression_thresholds: Optional[RegressionThresholds] = None


INTELLIGENCE_SCHEMA_VERSION = "1.0"


class ReportIntelligenceOut(BaseModel):
    """Deterministic execution intelligence section attached to generated reports (Phase 4.11/4.12)."""

    schema_version: str = INTELLIGENCE_SCHEMA_VERSION
    generated_at: Optional[datetime] = None
    test_run_id: uuid.UUID
    baseline_run_id: Optional[uuid.UUID] = None
    execution_summary: ExecutionSummaryAnalyticsOut
    workflows: List[WorkflowAnalyticsItemOut] = Field(default_factory=list)
    endpoints: List[EndpointAnalyticsItemOut] = Field(default_factory=list)
    endpoint_attribution_available: bool = False
    bottlenecks: BottleneckAnalysisOut
    comparison: Optional[ExecutionComparisonOut] = None
    regressions: List[RegressionFindingOut] = Field(default_factory=list)
    data_warnings: List[str] = Field(default_factory=list)
    ai_narrative_status: Literal["completed", "skipped", "failed", "not_requested"] = "not_requested"


class ReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    report_id: uuid.UUID
    test_run_id: uuid.UUID
    report_type: str
    storage_path: str
    generated_at: datetime
    intelligence_schema_version: Optional[str] = None
    intelligence_generated_at: Optional[datetime] = None
    has_intelligence: bool = False

    @model_validator(mode="before")
    @classmethod
    def _populate_has_intelligence(cls, value: Any) -> Any:
        if isinstance(value, dict):
            if "has_intelligence" not in value:
                value["has_intelligence"] = value.get("intelligence_snapshot") is not None
            return value
        snap = getattr(value, "intelligence_snapshot", None)
        if not hasattr(value, "has_intelligence"):
            return {
                "report_id": value.report_id,
                "test_run_id": value.test_run_id,
                "report_type": value.report_type,
                "storage_path": value.storage_path,
                "generated_at": value.generated_at,
                "intelligence_schema_version": getattr(value, "intelligence_schema_version", None),
                "intelligence_generated_at": getattr(value, "intelligence_generated_at", None),
                "has_intelligence": snap is not None,
            }
        return value


class ReportExportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    export_id: uuid.UUID
    report_id: uuid.UUID
    export_format: str
    mime_type: Optional[str] = None
    file_size_bytes: Optional[int] = None
    status: str
    error_category: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None
    expired_at: Optional[datetime] = None


class ReportExportDeleteOut(BaseModel):
    export_id: uuid.UUID
    report_id: uuid.UUID
    status: str
    deleted: bool
    artifact_deleted: bool
    artifact_existed: bool
    orphan_pending_cleanup: bool = False


class EvidenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    evidence_id: uuid.UUID
    test_run_id: uuid.UUID
    result_id: Optional[uuid.UUID] = None
    defect_id: Optional[uuid.UUID] = None
    evidence_type: str
    storage_path: str
    content_type: Optional[str] = None
    step_id: Optional[str] = None
    file_size_bytes: Optional[int] = None
    captured_at: Optional[datetime] = None
    evidence_metadata: Optional[Dict[str, Any]] = None
    created_at: datetime


class EvidenceDeleteOut(BaseModel):
    evidence_id: uuid.UUID
    deleted: bool
    artifact_deleted: bool
    artifact_existed: bool
    orphan_pending_cleanup: bool = False
