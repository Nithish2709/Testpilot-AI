"""Deterministic, read-only execution analytics and bottleneck detection service (Phase 4.9)."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
import uuid
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.models import PerformanceMetric, TestResult, TestRun, User
from app.schemas.analytics import (
    BottleneckAnalysisOut,
    BottleneckItemOut,
    BottleneckThresholds,
    EndpointAnalyticsItemOut,
    ExecutionSummaryAnalyticsOut,
    FailureCategoryCountOut,
    SlowStepItemOut,
    WorkflowAnalyticsItemOut,
)
from app.services.platform_service import TestRunService

_TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled"}
_MAX_SCAN_ROWS = 50000

_SUMMARY_METRIC_KEYS = (
    "total_requests",
    "failed_requests",
    "request_success_rate",
    "request_failure_rate",
    "avg_response_time_ms",
    "median_response_time_ms",
    "p95_response_time_ms",
    "p99_response_time_ms",
    "min_response_time_ms",
    "max_response_time_ms",
    "requests_per_second",
)


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _percentile(values: Sequence[float], p: float) -> Optional[float]:
    """Compute linear-interpolated percentile p in [0, 100] from numeric observations."""
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (len(ordered) - 1) * (p / 100.0)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(ordered[lo], 3)
    interp = ordered[lo] + (ordered[hi] - ordered[lo]) * (rank - lo)
    return round(interp, 3)


def _normalize_to_ms(value: float, unit: Optional[str]) -> float:
    u = (unit or "ms").strip().lower()
    if u in {"s", "sec", "second", "seconds"}:
        return float(value) * 1000.0
    if u in {"us", "microsecond", "microseconds"}:
        return float(value) / 1000.0
    return float(value)


def _normalize_rate_percent(value: float, unit: Optional[str]) -> float:
    u = (unit or "").strip().lower()
    val = float(value)
    if u in {"percent", "percentage", "%"}:
        return round(max(0.0, min(100.0, val)), 4)
    if u in {"ratio", "fraction"}:
        return round(max(0.0, min(100.0, val * 100.0)), 4)
    # Default heuristic when unit omitted: values in (0, 1] treated as ratio
    if 0.0 <= val <= 1.0:
        return round(val * 100.0, 4)
    return round(max(0.0, min(100.0, val)), 4)


def _labels_dedupe_key(labels: Any) -> str:
    if not isinstance(labels, dict):
        return "{}"
    return json.dumps(labels, sort_keys=True, default=str)


def _deduplicate_metrics(metrics: Iterable[PerformanceMetric]) -> Tuple[List[PerformanceMetric], int]:
    """
    Deduplicate PerformanceMetric rows by (metric_name, canonical labels), keeping latest recorded_at.
    Returns (deduplicated_rows, duplicate_count_ignored).
    """
    selected: Dict[Tuple[str, str], PerformanceMetric] = {}
    duplicates = 0
    for row in metrics:
        key = (str(row.metric_name).strip().lower(), _labels_dedupe_key(row.labels))
        existing = selected.get(key)
        if existing is None:
            selected[key] = row
        else:
            duplicates += 1
            existing_ts = _ensure_utc(existing.recorded_at) or datetime.min.replace(tzinfo=timezone.utc)
            row_ts = _ensure_utc(row.recorded_at) or datetime.min.replace(tzinfo=timezone.utc)
            if row_ts >= existing_ts:
                selected[key] = row
    return list(selected.values()), duplicates


def _classify_severity(measured: float, threshold: float) -> str:
    if threshold <= 0:
        return "medium"
    ratio = measured / threshold
    if ratio >= 3.0:
        return "critical"
    if ratio >= 2.0:
        return "high"
    if ratio >= 1.25:
        return "medium"
    return "low"


def _extract_endpoint_from_labels(labels: Any) -> Optional[str]:
    if not isinstance(labels, dict):
        return None
    for key in ("endpoint", "path", "route", "url"):
        val = labels.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_method_from_labels(labels: Any) -> Optional[str]:
    if not isinstance(labels, dict):
        return None
    val = labels.get("method") or labels.get("http_method")
    if isinstance(val, str) and val.strip():
        return val.strip().upper()
    return None


def _is_run_level_metric(metric: PerformanceMetric) -> bool:
    return _extract_endpoint_from_labels(metric.labels) is None


def _extract_numeric(data: Any, keys: Sequence[str]) -> Optional[float]:
    if not isinstance(data, dict):
        return None
    for k in keys:
        val = data.get(k)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            return float(val)
    return None


def _paginate_list(items: List[Any], page: int, page_size: int) -> Tuple[List[Any], Dict[str, Any]]:
    total = len(items)
    total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    start = (page - 1) * page_size
    end = start + page_size
    return items[start:end], {
        "page": page,
        "page_size": page_size,
        "total_items": total,
        "total_pages": total_pages,
        "has_next": page < total_pages,
        "has_previous": page > 1,
    }


class ExecutionAnalyticsService:
    """
    Computes deterministic, read-only performance and reliability analytics from persisted
    TestRun, TestResult, and PerformanceMetric rows.

    Never mutates execution results, never invents missing metrics, and never guesses endpoint
    attribution from unrelated workflow metadata.
    """

    @staticmethod
    def _load_authorized_run(db: Session, test_run_id: uuid.UUID, current_user: User) -> TestRun:
        return TestRunService.get_run_or_403(db, test_run_id, current_user)

    @staticmethod
    def _load_results(db: Session, test_run_id: uuid.UUID) -> List[TestResult]:
        stmt = (
            select(TestResult)
            .where(TestResult.test_run_id == test_run_id)
            .order_by(TestResult.executed_at.asc(), TestResult.result_id.asc())
            .limit(_MAX_SCAN_ROWS)
        )
        return list(db.execute(stmt).scalars().all())

    @staticmethod
    def _load_metrics(db: Session, test_run_id: uuid.UUID) -> List[PerformanceMetric]:
        stmt = (
            select(PerformanceMetric)
            .where(PerformanceMetric.test_run_id == test_run_id)
            .order_by(PerformanceMetric.recorded_at.asc(), PerformanceMetric.metric_id.asc())
            .limit(_MAX_SCAN_ROWS)
        )
        return list(db.execute(stmt).scalars().all())

    @classmethod
    def get_summary(
        cls,
        db: Session,
        test_run_id: uuid.UUID,
        current_user: User,
    ) -> ExecutionSummaryAnalyticsOut:
        run = cls._load_authorized_run(db, test_run_id, current_user)
        results = cls._load_results(db, test_run_id)
        raw_metrics = cls._load_metrics(db, test_run_id)
        dedup_metrics, dup_count = _deduplicate_metrics(raw_metrics)

        # Step counts directly from TestResult (authoritative)
        status_counts: Counter[str] = Counter()
        workflow_ids = set()
        step_durations: List[float] = []
        for r in results:
            status_counts[str(r.status).lower()] += 1
            actual = r.actual_value if isinstance(r.actual_value, dict) else {}
            wf_id = actual.get("workflow_id")
            if wf_id:
                workflow_ids.add(str(wf_id))
            dur = _extract_numeric(actual, ("duration_ms", "response_time_ms"))
            if dur is not None and dur >= 0:
                step_durations.append(dur)

        # Execution duration from TestRun timestamps
        exec_duration_ms: Optional[float] = None
        started_utc = _ensure_utc(run.started_at)
        completed_utc = _ensure_utc(run.completed_at)
        if started_utc and completed_utc and completed_utc >= started_utc:
            exec_duration_ms = round((completed_utc - started_utc).total_seconds() * 1000.0, 3)

        # Extract canonical run-level metrics (never substitute None with 0)
        run_level: Dict[str, PerformanceMetric] = {}
        for m in dedup_metrics:
            if _is_run_level_metric(m):
                run_level[str(m.metric_name).strip().lower()] = m

        def _val(name: str) -> Optional[float]:
            m = run_level.get(name)
            return float(m.metric_value) if m is not None else None

        def _ms_val(name: str) -> Optional[float]:
            m = run_level.get(name)
            if m is None:
                return None
            return round(_normalize_to_ms(float(m.metric_value), m.unit), 3)

        total_req_f = _val("request_count")
        failed_req_f = _val("failure_count")
        total_requests = int(round(total_req_f)) if total_req_f is not None else None
        failed_requests = int(round(failed_req_f)) if failed_req_f is not None else None

        # Failure/success rates computed only when supported by persisted data
        failure_rate_pct: Optional[float] = None
        success_rate_pct: Optional[float] = None
        if "failure_rate" in run_level:
            fr_m = run_level["failure_rate"]
            failure_rate_pct = _normalize_rate_percent(float(fr_m.metric_value), fr_m.unit)
            success_rate_pct = round(max(0.0, 100.0 - failure_rate_pct), 4)
        elif total_requests is not None and total_requests > 0 and failed_requests is not None:
            failure_rate_pct = round((failed_requests / total_requests) * 100.0, 4)
            success_rate_pct = round(max(0.0, 100.0 - failure_rate_pct), 4)

        avg_ms = _ms_val("avg_response_time")
        median_ms = _ms_val("median_response_time")
        p95_ms = _ms_val("p95_response_time")
        p99_ms = _ms_val("p99_response_time")
        min_ms = _ms_val("min_response_time")
        max_ms = _ms_val("max_response_time")
        rps = round(_val("requests_per_second"), 4) if _val("requests_per_second") is not None else None

        # Fall back to linear-interpolated percentiles strictly from observed step durations
        if step_durations:
            if avg_ms is None:
                avg_ms = round(sum(step_durations) / len(step_durations), 3)
            if median_ms is None:
                median_ms = _percentile(step_durations, 50.0)
            if p95_ms is None:
                p95_ms = _percentile(step_durations, 95.0)
            if p99_ms is None:
                p99_ms = _percentile(step_durations, 99.0)
            if min_ms is None:
                min_ms = round(min(step_durations), 3)
            if max_ms is None:
                max_ms = round(max(step_durations), 3)

        summary_vals = {
            "total_requests": total_requests,
            "failed_requests": failed_requests,
            "request_success_rate": success_rate_pct,
            "request_failure_rate": failure_rate_pct,
            "avg_response_time_ms": avg_ms,
            "median_response_time_ms": median_ms,
            "p95_response_time_ms": p95_ms,
            "p99_response_time_ms": p99_ms,
            "min_response_time_ms": min_ms,
            "max_response_time_ms": max_ms,
            "requests_per_second": rps,
        }
        available = [k for k in _SUMMARY_METRIC_KEYS if summary_vals[k] is not None]
        unavailable = [k for k in _SUMMARY_METRIC_KEYS if summary_vals[k] is None]

        note: Optional[str] = None
        if run.status not in _TERMINAL_RUN_STATUSES:
            note = f"TestRun is currently '{run.status}'; metrics reflect partial persisted data only."
        elif run.status == "cancelled":
            note = "TestRun was cancelled; metrics reflect only observations persisted prior to cancellation."

        return ExecutionSummaryAnalyticsOut(
            test_run_id=run.test_run_id,
            run_status=run.status,
            is_terminal=run.status in _TERMINAL_RUN_STATUSES,
            started_at=run.started_at,
            completed_at=run.completed_at,
            execution_duration_ms=exec_duration_ms,
            total_workflows=len(workflow_ids),
            total_executed_steps=len(results),
            passed_steps=status_counts.get("passed", 0),
            failed_steps=status_counts.get("failed", 0),
            skipped_steps=status_counts.get("skipped", 0),
            error_steps=status_counts.get("error", 0),
            total_requests=total_requests,
            failed_requests=failed_requests,
            request_success_rate=success_rate_pct,
            request_failure_rate=failure_rate_pct,
            avg_response_time_ms=avg_ms,
            median_response_time_ms=median_ms,
            p95_response_time_ms=p95_ms,
            p99_response_time_ms=p99_ms,
            min_response_time_ms=min_ms,
            max_response_time_ms=max_ms,
            requests_per_second=rps,
            metrics_available=available,
            metrics_unavailable=unavailable,
            duplicate_metrics_ignored=dup_count,
            note=note,
        )

    @classmethod
    def get_workflow_analytics(
        cls,
        db: Session,
        test_run_id: uuid.UUID,
        current_user: User,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[WorkflowAnalyticsItemOut], Dict[str, Any]]:
        cls._load_authorized_run(db, test_run_id, current_user)
        results = cls._load_results(db, test_run_id)

        grouped: Dict[str, List[TestResult]] = defaultdict(list)
        for r in results:
            actual = r.actual_value if isinstance(r.actual_value, dict) else {}
            wf_key = str(actual.get("workflow_id") or r.task_id or "unassigned")
            grouped[wf_key].append(r)

        items: List[WorkflowAnalyticsItemOut] = []
        for wf_id, rows in sorted(grouped.items()):
            exec_ids = {str(r.execution_id) for r in rows if r.execution_id is not None}
            counts: Counter[str] = Counter(str(r.status).lower() for r in rows)
            total = len(rows)
            passed = counts.get("passed", 0)
            failed = counts.get("failed", 0)
            skipped = counts.get("skipped", 0)
            errored = counts.get("error", 0)
            executed_non_skipped = passed + failed + errored

            success_rate = round((passed / executed_non_skipped) * 100.0, 4) if executed_non_skipped > 0 else None
            failure_rate = (
                round(((failed + errored) / executed_non_skipped) * 100.0, 4)
                if executed_non_skipped > 0
                else None
            )

            durations: List[float] = []
            step_records: List[SlowStepItemOut] = []
            fail_cats: Counter[str] = Counter()
            for r in rows:
                actual = r.actual_value if isinstance(r.actual_value, dict) else {}
                dur = _extract_numeric(actual, ("duration_ms", "response_time_ms"))
                if dur is not None and dur >= 0:
                    durations.append(dur)
                    step_records.append(
                        SlowStepItemOut(
                            step_id=str(actual.get("step_id") or r.result_id),
                            test_name=r.test_name,
                            duration_ms=round(dur, 3),
                            status=r.status,
                        )
                    )
                if str(r.status).lower() in ("failed", "error"):
                    cat = str(actual.get("error_category") or "uncategorized")
                    fail_cats[cat] += 1

            step_records.sort(key=lambda s: s.duration_ms, reverse=True)
            avg_dur = round(sum(durations) / len(durations), 3) if durations else None

            items.append(
                WorkflowAnalyticsItemOut(
                    workflow_id=wf_id,
                    execution_count=max(1, len(exec_ids)) if exec_ids else 1,
                    total_steps=total,
                    passed_steps=passed,
                    failed_steps=failed,
                    skipped_steps=skipped,
                    error_steps=errored,
                    success_rate=success_rate,
                    failure_rate=failure_rate,
                    avg_execution_duration_ms=avg_dur,
                    slowest_steps=step_records[:5],
                    frequent_failure_categories=[
                        FailureCategoryCountOut(category=k, count=v)
                        for k, v in fail_cats.most_common(5)
                    ],
                )
            )

        return _paginate_list(items, page, page_size)

    @classmethod
    def get_endpoint_analytics(
        cls,
        db: Session,
        test_run_id: uuid.UUID,
        current_user: User,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[EndpointAnalyticsItemOut], Dict[str, Any], bool]:
        """
        Aggregate metrics strictly from explicitly attributed endpoint labels/fields.
        Never guesses endpoints from unrelated workflow names or metadata.
        """
        cls._load_authorized_run(db, test_run_id, current_user)
        raw_metrics = cls._load_metrics(db, test_run_id)
        dedup_metrics, _ = _deduplicate_metrics(raw_metrics)
        results = cls._load_results(db, test_run_id)

        metric_groups: Dict[Tuple[str, Optional[str]], Dict[str, PerformanceMetric]] = defaultdict(dict)
        status_dist: Dict[Tuple[str, Optional[str]], Counter[str]] = defaultdict(Counter)
        raw_latencies: Dict[Tuple[str, Optional[str]], List[float]] = defaultdict(list)
        result_counts: Dict[Tuple[str, Optional[str]], List[int]] = defaultdict(lambda: [0, 0])  # [total, failed]

        for m in dedup_metrics:
            ep = _extract_endpoint_from_labels(m.labels)
            if not ep:
                continue
            method = _extract_method_from_labels(m.labels)
            key = (ep, method)
            metric_groups[key][str(m.metric_name).strip().lower()] = m
            if isinstance(m.labels, dict) and isinstance(m.labels.get("status_distribution"), dict):
                for code, cnt in m.labels["status_distribution"].items():
                    if isinstance(cnt, (int, float)):
                        status_dist[key][str(code)] += int(cnt)

        for r in results:
            actual = r.actual_value if isinstance(r.actual_value, dict) else {}
            ep = _extract_endpoint_from_labels(actual)
            if not ep:
                continue
            method = _extract_method_from_labels(actual)
            key = (ep, method)
            result_counts[key][0] += 1
            if str(r.status).lower() in ("failed", "error"):
                result_counts[key][1] += 1
            dur = _extract_numeric(actual, ("response_time_ms", "duration_ms"))
            if dur is not None and dur >= 0:
                raw_latencies[key].append(dur)
            code = actual.get("http_status") or actual.get("status_code")
            if code is not None:
                status_dist[key][str(code)] += 1

        all_keys = sorted(set(metric_groups.keys()) | set(result_counts.keys()))
        if not all_keys:
            _, meta = _paginate_list([], page, page_size)
            return [], meta, False

        items: List[EndpointAnalyticsItemOut] = []
        for ep, method in all_keys:
            key = (ep, method)
            mg = metric_groups.get(key, {})
            rc_total, rc_failed = result_counts.get(key, [0, 0])
            lats = raw_latencies.get(key, [])

            req_count = int(round(float(mg["request_count"].metric_value))) if "request_count" in mg else (rc_total if rc_total > 0 else None)
            fail_count = int(round(float(mg["failure_count"].metric_value))) if "failure_count" in mg else (rc_failed if rc_total > 0 else None)

            avg_ms = round(_normalize_to_ms(float(mg["avg_response_time"].metric_value), mg["avg_response_time"].unit), 3) if "avg_response_time" in mg else (round(sum(lats) / len(lats), 3) if lats else None)
            p95_ms = round(_normalize_to_ms(float(mg["p95_response_time"].metric_value), mg["p95_response_time"].unit), 3) if "p95_response_time" in mg else _percentile(lats, 95.0)
            p99_ms = round(_normalize_to_ms(float(mg["p99_response_time"].metric_value), mg["p99_response_time"].unit), 3) if "p99_response_time" in mg else _percentile(lats, 99.0)

            err_rate: Optional[float] = None
            if "failure_rate" in mg:
                err_rate = _normalize_rate_percent(float(mg["failure_rate"].metric_value), mg["failure_rate"].unit)
            elif req_count is not None and req_count > 0 and fail_count is not None:
                err_rate = round((fail_count / req_count) * 100.0, 4)

            items.append(
                EndpointAnalyticsItemOut(
                    endpoint=ep,
                    method=method,
                    request_count=req_count,
                    failure_count=fail_count,
                    avg_response_time_ms=avg_ms,
                    p95_response_time_ms=p95_ms,
                    p99_response_time_ms=p99_ms,
                    error_rate=err_rate,
                    http_status_distribution=dict(status_dist.get(key, {})),
                )
            )

        page_items, meta = _paginate_list(items, page, page_size)
        return page_items, meta, True

    @classmethod
    def detect_bottlenecks(
        cls,
        db: Session,
        test_run_id: uuid.UUID,
        current_user: User,
        *,
        thresholds: Optional[BottleneckThresholds] = None,
        severity_filter: Optional[str] = None,
    ) -> BottleneckAnalysisOut:
        run = cls._load_authorized_run(db, test_run_id, current_user)
        cfg = thresholds or BottleneckThresholds()
        raw_metrics = cls._load_metrics(db, test_run_id)
        dedup_metrics, _ = _deduplicate_metrics(raw_metrics)
        results = cls._load_results(db, test_run_id)

        bottlenecks: List[BottleneckItemOut] = []
        insufficient: List[str] = []

        # Collect metric IDs by canonical name
        metric_by_target: Dict[Tuple[str, str], PerformanceMetric] = {}
        for m in dedup_metrics:
            ep = _extract_endpoint_from_labels(m.labels) or "run"
            metric_by_target[(ep, str(m.metric_name).strip().lower())] = m

        targets = sorted({ep for ep, _ in metric_by_target.keys()})
        if not targets:
            insufficient.append("performance_metrics")

        for target in targets:
            avg_m = metric_by_target.get((target, "avg_response_time"))
            p95_m = metric_by_target.get((target, "p95_response_time"))
            min_m = metric_by_target.get((target, "min_response_time"))
            max_m = metric_by_target.get((target, "max_response_time"))
            fr_m = metric_by_target.get((target, "failure_rate"))
            req_m = metric_by_target.get((target, "request_count"))
            fail_m = metric_by_target.get((target, "failure_count"))

            if avg_m is not None:
                avg_ms = _normalize_to_ms(float(avg_m.metric_value), avg_m.unit)
                if avg_ms > cfg.high_avg_response_time_ms:
                    bottlenecks.append(
                        BottleneckItemOut(
                            category="high_response_time",
                            severity=_classify_severity(avg_ms, cfg.high_avg_response_time_ms),
                            measured_value=round(avg_ms, 3),
                            unit="ms",
                            threshold=cfg.high_avg_response_time_ms,
                            affected_target=target,
                            supporting_metric_ids=[str(avg_m.metric_id)],
                            summary=f"Average response time ({avg_ms:.1f} ms) exceeds threshold ({cfg.high_avg_response_time_ms:.1f} ms).",
                        )
                    )
            else:
                insufficient.append(f"{target}:avg_response_time")

            if p95_m is not None:
                p95_ms = _normalize_to_ms(float(p95_m.metric_value), p95_m.unit)
                if p95_ms > cfg.high_p95_response_time_ms:
                    bottlenecks.append(
                        BottleneckItemOut(
                            category="high_p95_latency",
                            severity=_classify_severity(p95_ms, cfg.high_p95_response_time_ms),
                            measured_value=round(p95_ms, 3),
                            unit="ms",
                            threshold=cfg.high_p95_response_time_ms,
                            affected_target=target,
                            supporting_metric_ids=[str(p95_m.metric_id)],
                            summary=f"P95 latency ({p95_ms:.1f} ms) exceeds threshold ({cfg.high_p95_response_time_ms:.1f} ms).",
                        )
                    )

            err_pct: Optional[float] = None
            err_refs: List[str] = []
            if fr_m is not None:
                err_pct = _normalize_rate_percent(float(fr_m.metric_value), fr_m.unit)
                err_refs = [str(fr_m.metric_id)]
            elif req_m is not None and fail_m is not None and float(req_m.metric_value) > 0:
                err_pct = (float(fail_m.metric_value) / float(req_m.metric_value)) * 100.0
                err_refs = [str(req_m.metric_id), str(fail_m.metric_id)]

            if err_pct is not None and err_pct > cfg.high_failure_rate_percent:
                bottlenecks.append(
                    BottleneckItemOut(
                        category="high_failure_rate",
                        severity=_classify_severity(err_pct, max(0.1, cfg.high_failure_rate_percent)),
                        measured_value=round(err_pct, 4),
                        unit="percent",
                        threshold=cfg.high_failure_rate_percent,
                        affected_target=target,
                        supporting_metric_ids=err_refs,
                        summary=f"Failure rate ({err_pct:.2f}%) exceeds threshold ({cfg.high_failure_rate_percent:.2f}%).",
                    )
                )

            if avg_m is not None and max_m is not None:
                avg_ms = _normalize_to_ms(float(avg_m.metric_value), avg_m.unit)
                max_ms = _normalize_to_ms(float(max_m.metric_value), max_m.unit)
                if avg_ms > 0:
                    ratio = max_ms / avg_ms
                    if ratio > cfg.high_latency_variation_ratio:
                        refs = [str(avg_m.metric_id), str(max_m.metric_id)]
                        if min_m is not None:
                            refs.append(str(min_m.metric_id))
                        bottlenecks.append(
                            BottleneckItemOut(
                                category="high_latency_variation",
                                severity=_classify_severity(ratio, cfg.high_latency_variation_ratio),
                                measured_value=round(ratio, 3),
                                unit="ratio",
                                threshold=cfg.high_latency_variation_ratio,
                                affected_target=target,
                                supporting_metric_ids=refs,
                                summary=f"Max/avg latency ratio ({ratio:.2f}x) exceeds threshold ({cfg.high_latency_variation_ratio:.2f}x).",
                            )
                        )

        # Slow workflow steps from TestResult
        for r in results:
            actual = r.actual_value if isinstance(r.actual_value, dict) else {}
            dur = _extract_numeric(actual, ("duration_ms", "response_time_ms"))
            if dur is not None and dur > cfg.slow_step_duration_ms:
                step_label = str(actual.get("step_id") or r.test_name)
                bottlenecks.append(
                    BottleneckItemOut(
                        category="slow_workflow_step",
                        severity=_classify_severity(dur, cfg.slow_step_duration_ms),
                        measured_value=round(dur, 3),
                        unit="ms",
                        threshold=cfg.slow_step_duration_ms,
                        affected_target=step_label,
                        supporting_metric_ids=[str(r.result_id)],
                        summary=f"Workflow step '{step_label}' took {dur:.1f} ms (threshold {cfg.slow_step_duration_ms:.1f} ms).",
                    )
                )

        if severity_filter:
            target_sev = severity_filter.strip().lower()
            bottlenecks = [b for b in bottlenecks if b.severity == target_sev]

        return BottleneckAnalysisOut(
            test_run_id=run.test_run_id,
            run_status=run.status,
            thresholds=cfg,
            total_bottlenecks=len(bottlenecks),
            items=bottlenecks,
            insufficient_data_metrics=sorted(set(insufficient)),
        )
