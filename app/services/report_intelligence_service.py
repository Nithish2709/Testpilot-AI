"""Deterministic report intelligence builder and durable snapshot validator (Phase 4.11/4.12)."""

import copy
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
import uuid
from pydantic import ValidationError
from sqlalchemy.orm import Session
from app.core.exceptions import NotFoundError, ValidationDomainError
from app.models import Report, TestRun, User
from app.schemas.analytics import (
    BottleneckThresholds,
    RegressionThresholds,
)
from app.schemas.execution_reports import INTELLIGENCE_SCHEMA_VERSION, ReportIntelligenceOut
from app.services.execution_analytics_service import ExecutionAnalyticsService
from app.services.execution_comparison_service import ExecutionComparisonService

SUPPORTED_INTELLIGENCE_SCHEMA_VERSIONS = {INTELLIGENCE_SCHEMA_VERSION}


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

    @staticmethod
    def validate_snapshot_for_persistence(
        intelligence: ReportIntelligenceOut | Dict[str, Any],
        *,
        ai_narrative_status: Optional[str] = None,
        generated_at: Optional[datetime] = None,
    ) -> Tuple[Dict[str, Any], str, datetime]:
        """
        Validate a ReportIntelligenceOut bundle before persisting it to PostgreSQL.

        Returns (validated_json_dict, schema_version, generated_at_utc).
        """
        gen_ts = generated_at or datetime.now(timezone.utc)
        if gen_ts.tzinfo is None:
            gen_ts = gen_ts.replace(tzinfo=timezone.utc)
        else:
            gen_ts = gen_ts.astimezone(timezone.utc)

        if isinstance(intelligence, ReportIntelligenceOut):
            payload = intelligence.model_dump(mode="python")
        elif isinstance(intelligence, dict):
            payload = copy.deepcopy(intelligence)
        else:
            raise ValidationDomainError(
                code="INVALID_INTELLIGENCE_SNAPSHOT",
                message="Report intelligence snapshot must be a valid ReportIntelligenceOut or dictionary.",
            )

        schema_ver = str(payload.get("schema_version") or INTELLIGENCE_SCHEMA_VERSION)
        if schema_ver not in SUPPORTED_INTELLIGENCE_SCHEMA_VERSIONS:
            raise ValidationDomainError(
                code="UNSUPPORTED_INTELLIGENCE_SCHEMA",
                message=f"Unsupported report intelligence schema version '{schema_ver}'.",
            )

        payload["schema_version"] = schema_ver
        payload["generated_at"] = gen_ts
        if ai_narrative_status is not None:
            payload["ai_narrative_status"] = ai_narrative_status

        try:
            validated = ReportIntelligenceOut.model_validate(payload)
        except ValidationError as exc:
            raise ValidationDomainError(
                code="INVALID_INTELLIGENCE_SNAPSHOT",
                message="Report intelligence snapshot failed schema validation.",
            ) from exc

        return validated.model_dump(mode="json"), schema_ver, gen_ts

    @staticmethod
    def load_persisted_snapshot(report: Report) -> ReportIntelligenceOut:
        """
        Load and validate the persisted intelligence snapshot stored on Report.

        Never silently recalculates or regenerates missing historical data.
        """
        raw = report.intelligence_snapshot
        if raw is None:
            raise NotFoundError(
                code="INTELLIGENCE_NOT_AVAILABLE",
                message="No persisted intelligence snapshot is available for this report.",
            )
        if not isinstance(raw, dict):
            raise ValidationDomainError(
                code="CORRUPTED_INTELLIGENCE_SNAPSHOT",
                message="Persisted report intelligence snapshot is malformed.",
            )

        schema_ver = str(
            report.intelligence_schema_version
            or raw.get("schema_version")
            or ""
        ).strip()
        if schema_ver not in SUPPORTED_INTELLIGENCE_SCHEMA_VERSIONS:
            raise ValidationDomainError(
                code="UNSUPPORTED_INTELLIGENCE_SCHEMA",
                message=f"Report intelligence schema version '{schema_ver or 'missing'}' is not supported.",
            )

        # Copy so callers/validation cannot accidentally mutate the ORM-tracked JSON dict
        snapshot_copy = copy.deepcopy(raw)
        try:
            return ReportIntelligenceOut.model_validate(snapshot_copy)
        except ValidationError as exc:
            raise ValidationDomainError(
                code="CORRUPTED_INTELLIGENCE_SNAPSHOT",
                message="Persisted report intelligence snapshot failed schema validation.",
            ) from exc
