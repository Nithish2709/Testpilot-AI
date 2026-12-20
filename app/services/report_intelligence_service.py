"""Deterministic report intelligence builder integrating Phase 4.9 analytics and Phase 4.10 comparison."""

from typing import List, Optional
import uuid
from sqlalchemy.orm import Session
from app.models import TestRun, User
from app.schemas.analytics import (
    BottleneckThresholds,
    RegressionThresholds,
)
from app.schemas.execution_reports import ReportIntelligenceOut
from app.services.execution_analytics_service import ExecutionAnalyticsService
from app.services.execution_comparison_service import ExecutionComparisonService


class ReportIntelligenceService:
    """
    Builds validated, deterministic report intelligence bundles from persisted TestRun data.

    AI narrative generators receive this structured bundle as read-only input and must never
    invent metrics or mutate calculated values.
    """

    @staticmethod
    def build_intelligence(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        current_user: User,
        baseline_run_id: Optional[uuid.UUID] = None,
        bottleneck_thresholds: Optional[BottleneckThresholds] = None,
        regression_thresholds: Optional[RegressionThresholds] = None,
        workflow_limit: int = 50,
        endpoint_limit: int = 50,
    ) -> ReportIntelligenceOut:
        summary = ExecutionAnalyticsService.get_summary(db, test_run_id, current_user)
        workflows, _ = ExecutionAnalyticsService.get_workflow_analytics(
            db, test_run_id, current_user, page=1, page_size=workflow_limit
        )
        endpoints, _, ep_available = ExecutionAnalyticsService.get_endpoint_analytics(
            db, test_run_id, current_user, page=1, page_size=endpoint_limit
        )
        bottlenecks = ExecutionAnalyticsService.detect_bottlenecks(
            db, test_run_id, current_user, thresholds=bottleneck_thresholds
        )

        warnings: List[str] = []
        if summary.note:
            warnings.append(summary.note)
        if not ep_available:
            warnings.append("Endpoint-level metrics are unavailable for this test run.")

        comparison = None
        regressions = []
        if baseline_run_id is not None:
            comparison = ExecutionComparisonService.compare_runs(
                db,
                test_run_id=test_run_id,
                baseline_run_id=baseline_run_id,
                current_user=current_user,
                thresholds=regression_thresholds,
            )
            regressions = list(comparison.regressions)
            warnings.extend(comparison.warnings)

        return ReportIntelligenceOut(
            test_run_id=test_run_id,
            baseline_run_id=baseline_run_id,
            execution_summary=summary,
            workflows=workflows,
            endpoints=endpoints,
            endpoint_attribution_available=ep_available,
            bottlenecks=bottlenecks,
            comparison=comparison,
            regressions=regressions,
            data_warnings=warnings,
            ai_narrative_status="not_requested",
        )

    @staticmethod
    def build_intelligence_for_worker(
        db: Session,
        *,
        run: TestRun,
        baseline_run_id: Optional[uuid.UUID] = None,
        bottleneck_thresholds: Optional[BottleneckThresholds] = None,
        regression_thresholds: Optional[RegressionThresholds] = None,
    ) -> ReportIntelligenceOut:
        """
        Internal worker helper constructing intelligence for a pre-authorized TestRun.

        Uses a minimal system-scoped User proxy carrying admin read privileges solely inside
        the background task after API-layer ownership verification already passed.
        """
        worker_reader = User(
            user_id=uuid.UUID(int=0),
            username="celery_report_worker",
            email="worker@internal.local",
            password_hash="",
            role="admin",
        )
        return ReportIntelligenceService.build_intelligence(
            db,
            test_run_id=run.test_run_id,
            current_user=worker_reader,
            baseline_run_id=baseline_run_id,
            bottleneck_thresholds=bottleneck_thresholds,
            regression_thresholds=regression_thresholds,
        )
