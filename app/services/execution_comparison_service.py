"""Deterministic historical TestRun comparison and regression detection service (Phase 4.10)."""

from dataclasses import dataclass
from typing import List, Literal, Optional, Tuple
import uuid
from sqlalchemy.orm import Session
from app.core.exceptions import ValidationDomainError
from app.models import TestRun, User
from app.schemas.analytics import (
    ComparisonSummaryOut,
    ExecutionComparisonOut,
    ExecutionSummaryAnalyticsOut,
    MetricComparisonOut,
    RegressionFindingOut,
    RegressionThresholds,
)
from app.services.execution_analytics_service import ExecutionAnalyticsService
from app.services.platform_service import TestRunService

_Polarity = Literal["lower_is_better", "higher_is_better", "neutral"]


@dataclass(frozen=True)
class _MetricSpec:
    name: str
    unit: str
    polarity: _Polarity
    threshold_mode: Literal["percent", "pp", "count", "none"]


_COMPARABLE_METRICS: Tuple[_MetricSpec, ...] = (
    _MetricSpec("avg_response_time_ms", "ms", "lower_is_better", "percent"),
    _MetricSpec("median_response_time_ms", "ms", "lower_is_better", "percent"),
    _MetricSpec("p95_response_time_ms", "ms", "lower_is_better", "percent"),
    _MetricSpec("p99_response_time_ms", "ms", "lower_is_better", "percent"),
    _MetricSpec("min_response_time_ms", "ms", "lower_is_better", "percent"),
    _MetricSpec("max_response_time_ms", "ms", "lower_is_better", "percent"),
    _MetricSpec("requests_per_second", "req/s", "higher_is_better", "percent"),
    _MetricSpec("request_failure_rate", "percent", "lower_is_better", "pp"),
    _MetricSpec("request_success_rate", "percent", "higher_is_better", "pp"),
    _MetricSpec("total_requests", "count", "neutral", "none"),
    _MetricSpec("failed_requests", "count", "lower_is_better", "count"),
    _MetricSpec("passed_steps", "count", "neutral", "none"),
    _MetricSpec("failed_steps", "count", "lower_is_better", "count"),
    _MetricSpec("execution_duration_ms", "ms", "lower_is_better", "percent"),
)


def _threshold_for_metric(spec: _MetricSpec, thresholds: RegressionThresholds) -> Optional[float]:
    if spec.name == "p95_response_time_ms":
        return thresholds.p95_increase_percent
    if spec.name in (
        "avg_response_time_ms",
        "median_response_time_ms",
        "p99_response_time_ms",
        "min_response_time_ms",
        "max_response_time_ms",
        "execution_duration_ms",
    ):
        return thresholds.response_time_increase_percent
    if spec.name == "requests_per_second":
        return thresholds.throughput_decrease_percent
    if spec.name in ("request_failure_rate", "request_success_rate"):
        return thresholds.failure_rate_increase_percent
    if spec.name in ("failed_requests", "failed_steps"):
        return float(thresholds.functional_failure_increase_count)
    return None


def _classify_severity(observed_delta: float, threshold: float) -> Literal["low", "medium", "high", "critical"]:
    if threshold <= 0:
        if observed_delta >= 5:
            return "critical"
        if observed_delta >= 3:
            return "high"
        if observed_delta >= 2:
            return "medium"
        return "low"
    ratio = observed_delta / threshold
    if ratio >= 3.0:
        return "critical"
    if ratio >= 2.0:
        return "high"
    if ratio >= 1.25:
        return "medium"
    return "low"


def _compare_single_metric(
    spec: _MetricSpec,
    baseline_val: Optional[float],
    current_val: Optional[float],
    thresholds: RegressionThresholds,
) -> Tuple[MetricComparisonOut, Optional[RegressionFindingOut]]:
    threshold = _threshold_for_metric(spec, thresholds)

    if baseline_val is None or current_val is None:
        missing_side = (
            "both runs"
            if baseline_val is None and current_val is None
            else ("baseline run" if baseline_val is None else "current run")
        )
        return (
            MetricComparisonOut(
                metric_name=spec.name,
                unit=spec.unit,
                baseline_value=baseline_val,
                current_value=current_val,
                absolute_diff=None,
                percentage_diff=None,
                direction="unavailable",
                classification="insufficient_data",
                sufficient_data=False,
                threshold=threshold,
                note=f"Metric unavailable in {missing_side}.",
            ),
            None,
        )

    b_val = float(baseline_val)
    c_val = float(current_val)
    abs_diff = round(c_val - b_val, 4)

    pct_diff: Optional[float] = None
    note: Optional[str] = None
    if b_val == 0.0:
        if c_val != 0.0:
            note = "Percentage change undefined because baseline value is zero."
    else:
        pct_diff = round(((c_val - b_val) / abs(b_val)) * 100.0, 4)

    if abs_diff > 0:
        direction: Literal["increased", "decreased", "unchanged", "unavailable"] = "increased"
    elif abs_diff < 0:
        direction = "decreased"
    else:
        direction = "unchanged"

    classification: Literal["regression", "improvement", "unchanged", "insufficient_data"] = "unchanged"
    finding: Optional[RegressionFindingOut] = None

    if abs_diff != 0 and spec.polarity != "neutral":
        is_worse = (
            (spec.polarity == "lower_is_better" and abs_diff > 0)
            or (spec.polarity == "higher_is_better" and abs_diff < 0)
        )

        if spec.threshold_mode == "percent":
            if pct_diff is not None:
                magnitude = abs(pct_diff)
                if is_worse and threshold is not None and magnitude > threshold:
                    classification = "regression"
                    finding = RegressionFindingOut(
                        metric_name=spec.name,
                        unit=spec.unit,
                        baseline_value=b_val,
                        current_value=c_val,
                        absolute_diff=abs_diff,
                        percentage_diff=pct_diff,
                        severity=_classify_severity(magnitude, threshold),
                        threshold=threshold,
                        explanation=(
                            f"Observed {spec.name} changed from {b_val} to {c_val} {spec.unit} "
                            f"({pct_diff:+.2f}%), exceeding the {threshold:.2f}% threshold."
                        ),
                    )
                elif not is_worse and threshold is not None and magnitude > threshold:
                    classification = "improvement"
            elif is_worse:
                # Zero baseline increased to positive value — flag regression conservatively if lower_is_better
                note = "Percentage change undefined because baseline value is zero; evaluated using absolute change."
                classification = "regression"
                finding = RegressionFindingOut(
                    metric_name=spec.name,
                    unit=spec.unit,
                    baseline_value=b_val,
                    current_value=c_val,
                    absolute_diff=abs_diff,
                    percentage_diff=None,
                    severity="low",
                    threshold=threshold if threshold is not None else 0.0,
                    explanation=(
                        f"Observed {spec.name} increased from 0 to {c_val} {spec.unit} "
                        f"(absolute delta {abs_diff:+.4f} {spec.unit}; percentage change undefined)."
                    ),
                )
        elif spec.threshold_mode == "pp":
            pp_delta = abs(abs_diff)
            if is_worse and threshold is not None and pp_delta > threshold:
                classification = "regression"
                finding = RegressionFindingOut(
                    metric_name=spec.name,
                    unit=spec.unit,
                    baseline_value=b_val,
                    current_value=c_val,
                    absolute_diff=abs_diff,
                    percentage_diff=pct_diff,
                    severity=_classify_severity(pp_delta, threshold),
                    threshold=threshold,
                    explanation=(
                        f"Observed {spec.name} changed from {b_val:.2f}% to {c_val:.2f}% "
                        f"({abs_diff:+.2f} percentage points), exceeding the {threshold:.2f} pp threshold."
                    ),
                )
            elif not is_worse and threshold is not None and pp_delta > threshold:
                classification = "improvement"
        elif spec.threshold_mode == "count":
            cnt_delta = abs(abs_diff)
            if is_worse and threshold is not None and cnt_delta > threshold:
                classification = "regression"
                finding = RegressionFindingOut(
                    metric_name=spec.name,
                    unit=spec.unit,
                    baseline_value=b_val,
                    current_value=c_val,
                    absolute_diff=abs_diff,
                    percentage_diff=pct_diff,
                    severity=_classify_severity(cnt_delta, threshold),
                    threshold=threshold,
                    explanation=(
                        f"Observed {spec.name} increased from {int(b_val)} to {int(c_val)} "
                        f"(+{int(cnt_delta)}), exceeding the allowed increase of {int(threshold)}."
                    ),
                )
            elif not is_worse and threshold is not None and cnt_delta > threshold:
                classification = "improvement"

    return (
        MetricComparisonOut(
            metric_name=spec.name,
            unit=spec.unit,
            baseline_value=b_val,
            current_value=c_val,
            absolute_diff=abs_diff,
            percentage_diff=pct_diff,
            direction=direction,
            classification=classification,
            sufficient_data=True,
            threshold=threshold,
            note=note,
        ),
        finding,
    )


class ExecutionComparisonService:
    """
    Compares two TestRuns belonging to the same project using Phase 4.9 analytics summaries.

    Read-only, deterministic, unit-consistent, and evidence-based: never invents missing
    metrics and never claims a confirmed root cause.
    """

    @staticmethod
    def _load_same_project_runs(
        db: Session,
        current_run_id: uuid.UUID,
        baseline_run_id: uuid.UUID,
        current_user: User,
    ) -> Tuple[TestRun, TestRun]:
        current_run = TestRunService.get_run_or_403(db, current_run_id, current_user)
        baseline_run = TestRunService.get_run_or_403(db, baseline_run_id, current_user)
        if current_run.project_id != baseline_run.project_id:
            raise ValidationDomainError(
                code="CROSS_PROJECT_COMPARISON",
                message="Both test runs must belong to the same project to be compared.",
            )
        return current_run, baseline_run

    @classmethod
    def compare_runs(
        cls,
        db: Session,
        *,
        test_run_id: uuid.UUID,
        baseline_run_id: uuid.UUID,
        current_user: User,
        thresholds: Optional[RegressionThresholds] = None,
    ) -> ExecutionComparisonOut:
        current_run, baseline_run = cls._load_same_project_runs(
            db, test_run_id, baseline_run_id, current_user
        )
        cfg = thresholds or RegressionThresholds()

        # Reuse Phase 4.9 summary analytics (handles deduplication, unit normalization, percentiles)
        baseline_summary: ExecutionSummaryAnalyticsOut = ExecutionAnalyticsService.get_summary(
            db, baseline_run.test_run_id, current_user
        )
        current_summary: ExecutionSummaryAnalyticsOut = ExecutionAnalyticsService.get_summary(
            db, current_run.test_run_id, current_user
        )

        warnings: List[str] = []
        if baseline_run.status != "completed":
            warnings.append(
                f"Baseline run is in state '{baseline_run.status}'; comparison may reflect incomplete data."
            )
        if current_run.status != "completed":
            warnings.append(
                f"Current run is in state '{current_run.status}'; comparison may reflect incomplete data."
            )
        if baseline_run.test_run_id == current_run.test_run_id:
            warnings.append("Comparing a test run against itself.")

        metrics_out: List[MetricComparisonOut] = []
        regressions: List[RegressionFindingOut] = []
        compared = 0
        reg_count = 0
        imp_count = 0
        unchanged_count = 0
        insuff_count = 0

        for spec in _COMPARABLE_METRICS:
            b_val = getattr(baseline_summary, spec.name, None)
            c_val = getattr(current_summary, spec.name, None)
            comp, finding = _compare_single_metric(spec, b_val, c_val, cfg)
            metrics_out.append(comp)
            if comp.sufficient_data:
                compared += 1
            if comp.classification == "regression":
                reg_count += 1
            elif comp.classification == "improvement":
                imp_count += 1
            elif comp.classification == "unchanged":
                unchanged_count += 1
            else:
                insuff_count += 1
            if finding is not None:
                regressions.append(finding)

        if compared == 0:
            assessment: Literal["regressed", "improved", "stable", "insufficient_data"] = "insufficient_data"
        elif reg_count > 0:
            assessment = "regressed"
        elif imp_count > 0:
            assessment = "improved"
        else:
            assessment = "stable"

        summary = ComparisonSummaryOut(
            metrics_compared=compared,
            regressions_count=reg_count,
            improvements_count=imp_count,
            unchanged_count=unchanged_count,
            insufficient_data_count=insuff_count,
            overall_assessment=assessment,
        )

        return ExecutionComparisonOut(
            baseline_run_id=baseline_run.test_run_id,
            current_run_id=current_run.test_run_id,
            project_id=current_run.project_id,
            baseline_status=baseline_run.status,
            current_status=current_run.status,
            thresholds=cfg,
            summary=summary,
            metrics=metrics_out,
            regressions=regressions,
            warnings=warnings,
        )

    @classmethod
    def get_regressions(
        cls,
        db: Session,
        *,
        test_run_id: uuid.UUID,
        baseline_run_id: uuid.UUID,
        current_user: User,
        thresholds: Optional[RegressionThresholds] = None,
        severity_filter: Optional[str] = None,
    ) -> Tuple[List[RegressionFindingOut], ExecutionComparisonOut]:
        comparison = cls.compare_runs(
            db,
            test_run_id=test_run_id,
            baseline_run_id=baseline_run_id,
            current_user=current_user,
            thresholds=thresholds,
        )
        findings = comparison.regressions
        if severity_filter:
            sev = severity_filter.strip().lower()
            findings = [f for f in findings if f.severity == sev]
        return findings, comparison
