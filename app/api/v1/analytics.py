"""Execution analytics and deterministic bottleneck detection endpoints (Phase 4.9)."""

from typing import List, Literal, Optional
import uuid
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from app.api.deps import enforce_rate_limit, get_current_user, get_db_session
from app.models import User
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
from app.schemas.common import ApiResponse, PaginatedData, PaginationMeta
from app.services.execution_analytics_service import ExecutionAnalyticsService
from app.services.execution_comparison_service import ExecutionComparisonService

router = APIRouter(tags=["Analytics"], dependencies=[Depends(enforce_rate_limit)])


@router.get(
    "/test-runs/{test_run_id}/analytics/summary",
    response_model=ApiResponse[ExecutionSummaryAnalyticsOut],
    summary="Retrieve deterministic execution summary analytics for a test run",
)
def get_test_run_analytics_summary(
    test_run_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    summary = ExecutionAnalyticsService.get_summary(db, test_run_id, current_user)
    return ApiResponse(message="Execution analytics summary retrieved successfully", data=summary)


@router.get(
    "/test-runs/{test_run_id}/analytics/workflows",
    response_model=ApiResponse[PaginatedData[WorkflowAnalyticsItemOut]],
    summary="Retrieve workflow-level execution analytics for a test run",
)
def get_test_run_workflow_analytics(
    test_run_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    items, meta = ExecutionAnalyticsService.get_workflow_analytics(
        db, test_run_id, current_user, page=page, page_size=page_size
    )
    return ApiResponse(
        message="Workflow analytics retrieved successfully",
        data=PaginatedData(items=items, pagination=PaginationMeta(**meta)),
    )


@router.get(
    "/test-runs/{test_run_id}/analytics/endpoints",
    response_model=ApiResponse[PaginatedData[EndpointAnalyticsItemOut]],
    summary="Retrieve endpoint-level analytics where explicit endpoint attribution is persisted",
)
def get_test_run_endpoint_analytics(
    test_run_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    items, meta, available = ExecutionAnalyticsService.get_endpoint_analytics(
        db, test_run_id, current_user, page=page, page_size=page_size
    )
    msg = (
        "Endpoint analytics retrieved successfully"
        if available
        else "No endpoint-attributed metrics are persisted for this test run"
    )
    return ApiResponse(
        message=msg,
        data=PaginatedData(items=items, pagination=PaginationMeta(**meta)),
    )


@router.get(
    "/test-runs/{test_run_id}/analytics/bottlenecks",
    response_model=ApiResponse[BottleneckAnalysisOut],
    summary="Run deterministic performance bottleneck detection with configurable thresholds",
)
def get_test_run_bottlenecks(
    test_run_id: uuid.UUID,
    high_avg_response_time_ms: float = Query(default=1000.0, gt=0),
    high_p95_response_time_ms: float = Query(default=2000.0, gt=0),
    high_failure_rate_percent: float = Query(default=5.0, ge=0, le=100),
    slow_step_duration_ms: float = Query(default=2000.0, gt=0),
    high_latency_variation_ratio: float = Query(default=3.0, gt=1.0),
    severity: Optional[Literal["low", "medium", "high", "critical"]] = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    thresholds = BottleneckThresholds(
        high_avg_response_time_ms=high_avg_response_time_ms,
        high_p95_response_time_ms=high_p95_response_time_ms,
        high_failure_rate_percent=high_failure_rate_percent,
        slow_step_duration_ms=slow_step_duration_ms,
        high_latency_variation_ratio=high_latency_variation_ratio,
    )
    analysis = ExecutionAnalyticsService.detect_bottlenecks(
        db, test_run_id, current_user, thresholds=thresholds, severity_filter=severity
    )
    return ApiResponse(message="Bottleneck analysis completed successfully", data=analysis)


# ---------------------------------------------------------------------------
# Phase 4.10: Historical Execution Comparison & Regression Detection Endpoints
# ---------------------------------------------------------------------------

@router.get(
    "/test-runs/{test_run_id}/comparisons/{baseline_run_id}",
    response_model=ApiResponse[ExecutionComparisonOut],
    summary="Compare a TestRun against a baseline TestRun in the same project",
)
def compare_test_runs(
    test_run_id: uuid.UUID,
    baseline_run_id: uuid.UUID,
    response_time_increase_percent: float = Query(default=10.0, ge=0.0),
    p95_increase_percent: float = Query(default=10.0, ge=0.0),
    failure_rate_increase_percent: float = Query(default=1.0, ge=0.0),
    throughput_decrease_percent: float = Query(default=10.0, ge=0.0, le=100.0),
    functional_failure_increase_count: int = Query(default=0, ge=0),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    thresholds = RegressionThresholds(
        response_time_increase_percent=response_time_increase_percent,
        p95_increase_percent=p95_increase_percent,
        failure_rate_increase_percent=failure_rate_increase_percent,
        throughput_decrease_percent=throughput_decrease_percent,
        functional_failure_increase_count=functional_failure_increase_count,
    )
    comparison = ExecutionComparisonService.compare_runs(
        db,
        test_run_id=test_run_id,
        baseline_run_id=baseline_run_id,
        current_user=current_user,
        thresholds=thresholds,
    )
    return ApiResponse(message="Test run comparison completed successfully", data=comparison)


@router.get(
    "/test-runs/{test_run_id}/regressions/{baseline_run_id}",
    response_model=ApiResponse[List[RegressionFindingOut]],
    summary="Retrieve detected regressions for a TestRun compared against a baseline TestRun",
)
def get_test_run_regressions(
    test_run_id: uuid.UUID,
    baseline_run_id: uuid.UUID,
    response_time_increase_percent: float = Query(default=10.0, ge=0.0),
    p95_increase_percent: float = Query(default=10.0, ge=0.0),
    failure_rate_increase_percent: float = Query(default=1.0, ge=0.0),
    throughput_decrease_percent: float = Query(default=10.0, ge=0.0, le=100.0),
    functional_failure_increase_count: int = Query(default=0, ge=0),
    severity: Optional[Literal["low", "medium", "high", "critical"]] = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    thresholds = RegressionThresholds(
        response_time_increase_percent=response_time_increase_percent,
        p95_increase_percent=p95_increase_percent,
        failure_rate_increase_percent=failure_rate_increase_percent,
        throughput_decrease_percent=throughput_decrease_percent,
        functional_failure_increase_count=functional_failure_increase_count,
    )
    findings, _ = ExecutionComparisonService.get_regressions(
        db,
        test_run_id=test_run_id,
        baseline_run_id=baseline_run_id,
        current_user=current_user,
        thresholds=thresholds,
        severity_filter=severity,
    )
    return ApiResponse(message="Regression findings retrieved successfully", data=findings)
