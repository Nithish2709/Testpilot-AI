"""Pydantic v2 schemas for Phase 4.9 execution analytics and deterministic bottleneck detection."""

from datetime import datetime
from typing import Dict, List, Literal, Optional
import uuid
from pydantic import BaseModel, ConfigDict, Field


class BottleneckThresholds(BaseModel):
    """Configurable deterministic thresholds for performance bottleneck detection."""

    model_config = ConfigDict(extra="forbid")

    high_avg_response_time_ms: float = Field(default=1000.0, gt=0)
    high_p95_response_time_ms: float = Field(default=2000.0, gt=0)
    high_failure_rate_percent: float = Field(default=5.0, ge=0, le=100)
    slow_step_duration_ms: float = Field(default=2000.0, gt=0)
    high_latency_variation_ratio: float = Field(default=3.0, gt=1.0)


class ExecutionSummaryAnalyticsOut(BaseModel):
    """Structured summary metrics for a single TestRun (missing metrics remain None)."""

    test_run_id: uuid.UUID
    run_status: str
    is_terminal: bool
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    execution_duration_ms: Optional[float] = None

    total_workflows: int = 0
    total_executed_steps: int = 0
    passed_steps: int = 0
    failed_steps: int = 0
    skipped_steps: int = 0
    error_steps: int = 0

    total_requests: Optional[int] = None
    failed_requests: Optional[int] = None
    request_success_rate: Optional[float] = None
    request_failure_rate: Optional[float] = None

    avg_response_time_ms: Optional[float] = None
    median_response_time_ms: Optional[float] = None
    p95_response_time_ms: Optional[float] = None
    p99_response_time_ms: Optional[float] = None
    min_response_time_ms: Optional[float] = None
    max_response_time_ms: Optional[float] = None
    requests_per_second: Optional[float] = None

    metrics_available: List[str] = Field(default_factory=list)
    metrics_unavailable: List[str] = Field(default_factory=list)
    duplicate_metrics_ignored: int = 0
    note: Optional[str] = None


class SlowStepItemOut(BaseModel):
    step_id: str
    test_name: str
    duration_ms: float
    status: str


class FailureCategoryCountOut(BaseModel):
    category: str
    count: int


class WorkflowAnalyticsItemOut(BaseModel):
    workflow_id: str
    execution_count: int
    total_steps: int
    passed_steps: int
    failed_steps: int
    skipped_steps: int
    error_steps: int
    success_rate: Optional[float] = None
    failure_rate: Optional[float] = None
    avg_execution_duration_ms: Optional[float] = None
    slowest_steps: List[SlowStepItemOut] = Field(default_factory=list)
    frequent_failure_categories: List[FailureCategoryCountOut] = Field(default_factory=list)


class EndpointAnalyticsItemOut(BaseModel):
    endpoint: str
    method: Optional[str] = None
    request_count: Optional[int] = None
    failure_count: Optional[int] = None
    avg_response_time_ms: Optional[float] = None
    p95_response_time_ms: Optional[float] = None
    p99_response_time_ms: Optional[float] = None
    error_rate: Optional[float] = None
    http_status_distribution: Dict[str, int] = Field(default_factory=dict)


class BottleneckItemOut(BaseModel):
    category: Literal[
        "high_response_time",
        "high_p95_latency",
        "high_failure_rate",
        "slow_workflow_step",
        "high_latency_variation",
    ]
    severity: Literal["low", "medium", "high", "critical"]
    measured_value: float
    unit: str
    threshold: float
    affected_target: str
    supporting_metric_ids: List[str] = Field(default_factory=list)
    summary: str


class BottleneckAnalysisOut(BaseModel):
    test_run_id: uuid.UUID
    run_status: str
    thresholds: BottleneckThresholds
    total_bottlenecks: int
    items: List[BottleneckItemOut] = Field(default_factory=list)
    insufficient_data_metrics: List[str] = Field(default_factory=list)
