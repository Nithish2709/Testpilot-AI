"""Execution lifecycle recovery and reconciliation service (Phase 4.4)."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Set
import uuid
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from app.core.cache import CacheBackend, JobStore, get_cache_backend, job_store as default_job_store
from app.core.logging import get_logger
from app.core.middleware import log_audit_event
from app.models import TestResult, TestRun
from app.services.evidence_service import sanitize_text_secrets

logger = get_logger("execution_reconciliation")

_LOCK_PREFIX = "lock:test_run_exec:"
_TERMINAL_RUN_STATUSES: Set[str] = {"completed", "failed", "cancelled"}
_TERMINAL_JOB_STATUSES: Set[str] = {"completed", "partial", "failed", "cancelled"}
_ACTIVE_JOB_STATUSES: Set[str] = {"queued", "running"}

InconsistencyKind = Literal[
    "none",
    "job_running_run_queued",
    "job_failed_run_running",
    "run_cancelled_job_active",
    "job_queued_never_submitted",
    "celery_task_failed",
    "stale_execution_lock",
    "stale_cancel_signal",
    "abandoned_running_run",
    "results_persisted_job_stale",
]

ReconciliationAction = Literal[
    "none",
    "repaired",
    "would_repair",
    "skipped",
    "manual_investigation",
    "failed",
]

CeleryStatusLookup = Callable[[str], Optional[Dict[str, Any]]]


_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|authorization|cookie)\s*[:=]\s*([^\s,;'\"]+)"
)


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return _ensure_utc(parsed)
    except ValueError:
        return None


@dataclass(frozen=True)
class ReconciliationIssue:
    """Single detected lifecycle inconsistency."""

    kind: InconsistencyKind
    safe_to_repair: bool
    summary: str
    error_category: Optional[str] = None
    diagnostics: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TestRunReconciliationResult:
    """Outcome of reconciling a single TestRun against JobStore, locks, and Celery state."""

    test_run_id: uuid.UUID
    action: ReconciliationAction
    issues: List[ReconciliationIssue] = field(default_factory=list)
    repairs_applied: List[str] = field(default_factory=list)
    run_status_before: Optional[str] = None
    run_status_after: Optional[str] = None
    job_status_before: Optional[str] = None
    job_status_after: Optional[str] = None
    preserved_results_count: int = 0
    error_message: Optional[str] = None


@dataclass(frozen=True)
class ReconciliationSummary:
    """Bounded batch reconciliation summary for maintenance jobs and observability."""

    dry_run: bool
    inspected: int = 0
    repaired: int = 0
    skipped: int = 0
    failed: int = 0
    manual_investigation: int = 0
    items: List[TestRunReconciliationResult] = field(default_factory=list)


class ExecutionReconciliationService:
    """
    Detects and safely reconciles inconsistencies between:
    - TestRun database status
    - JobStore status and active-job pointers
    - Ownership-aware execution locks
    - Celery task execution state (via optional injected lookup)
    - Active in-process engine/lingering-future state (via optional orchestration service)

    Never blindly retries or restarts an uncertain already-started TestRun, never mutates
    completed or cancelled TestRun records, and never clobbers a valid active worker lock.
    """

    def __init__(
        self,
        *,
        cache_backend: Optional[CacheBackend] = None,
        job_store: Optional[JobStore] = None,
        orchestration_service: Optional[Any] = None,
        celery_status_lookup: Optional[CeleryStatusLookup] = None,
        abandoned_run_grace_seconds: float = 600.0,
        queued_submission_grace_seconds: float = 120.0,
    ) -> None:
        self._cache = cache_backend or get_cache_backend()
        self._job_store = job_store or default_job_store
        self._orchestration_service = orchestration_service
        self._celery_status_lookup = celery_status_lookup
        self._abandoned_run_grace_seconds = max(0.0, float(abandoned_run_grace_seconds))
        self._queued_submission_grace_seconds = max(0.0, float(queued_submission_grace_seconds))

    def _is_lingering_timeout_active(self, test_run_id: uuid.UUID) -> bool:
        if self._orchestration_service is None:
            return False
        active_fn = getattr(self._orchestration_service, "active_timed_out_run_ids", None)
        if not callable(active_fn):
            return False
        try:
            return test_run_id in set(active_fn())
        except Exception:
            return False

    def _lookup_celery_state(self, job_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if not job_id or self._celery_status_lookup is None:
            return None
        try:
            return self._celery_status_lookup(job_id)
        except Exception as exc:
            logger.warning(
                "reconciliation_celery_lookup_failed",
                job_id=job_id,
                error_type=type(exc).__name__,
            )
            return None

    @staticmethod
    def _count_persisted_results(db: Session, test_run_id: uuid.UUID) -> int:
        stmt = select(TestResult.result_id).where(TestResult.test_run_id == test_run_id)
        return len(db.execute(stmt).scalars().all())

    @staticmethod
    def _sanitize_diag_message(raw: Any, extra_secrets: Optional[Sequence[str]] = None) -> Optional[str]:
        if raw is None:
            return None
        text = str(raw).strip()
        if not text:
            return None
        redacted = sanitize_text_secrets(text, extra_secrets=extra_secrets)
        return _KV_SECRET_RE.sub(r"\1=[REDACTED]", redacted)

    def _detect_issues(
        self,
        *,
        run: TestRun,
        active_job_id: Optional[str],
        job_data: Optional[Dict[str, Any]],
        lock_owner: Optional[str],
        lingering_active: bool,
        celery_info: Optional[Dict[str, Any]],
        now: datetime,
        extra_secrets: Optional[Sequence[str]] = None,
    ) -> List[ReconciliationIssue]:
        issues: List[ReconciliationIssue] = []
        run_status = run.status
        job_status = (job_data or {}).get("status")
        celery_state = str((celery_info or {}).get("state") or "").upper()
        celery_err = self._sanitize_diag_message((celery_info or {}).get("error"), extra_secrets)
        celery_submitted = (celery_info or {}).get("submitted")

        # 1. Stale execution lock on a terminal TestRun (when no lingering future owns it)
        if lock_owner is not None and run_status in _TERMINAL_RUN_STATUSES and not lingering_active:
            issues.append(
                ReconciliationIssue(
                    kind="stale_execution_lock",
                    safe_to_repair=True,
                    summary="Execution lock remains set after TestRun reached a terminal state.",
                    error_category="stale_lock",
                    diagnostics={"run_status": run_status},
                )
            )

        # 1b. Stale cancellation signal left behind after TestRun reached a terminal state
        cancel_signal = self._cache.get_cancellation_signal(str(run.test_run_id))
        if (
            cancel_signal is not None
            and run_status in _TERMINAL_RUN_STATUSES
            and lock_owner is None
            and not lingering_active
        ):
            issues.append(
                ReconciliationIssue(
                    kind="stale_cancel_signal",
                    safe_to_repair=True,
                    summary="Cancellation signal remains set after TestRun reached a terminal state.",
                    error_category="stale_cancel_signal",
                    diagnostics={"run_status": run_status, "execution_id": cancel_signal.get("execution_id")},
                )
            )

        # 2. Cancelled TestRun with JobStore still queued/running or active_job pointer present
        if run_status == "cancelled" and (job_status in _ACTIVE_JOB_STATUSES or active_job_id is not None):
            issues.append(
                ReconciliationIssue(
                    kind="run_cancelled_job_active",
                    safe_to_repair=True,
                    summary="TestRun is cancelled while JobStore or active-job pointer remains active.",
                    error_category="cancelled",
                    diagnostics={"job_status": job_status, "has_active_pointer": active_job_id is not None},
                )
            )

        # 3. Terminal (completed/failed) TestRun with stale JobStore status or lingering active pointer
        if run_status in {"completed", "failed"} and (
            job_status in _ACTIVE_JOB_STATUSES or active_job_id is not None
        ):
            issues.append(
                ReconciliationIssue(
                    kind="results_persisted_job_stale",
                    safe_to_repair=True,
                    summary="TestRun is already terminal while JobStore or active-job pointer is still active.",
                    error_category="job_status_stale",
                    diagnostics={"run_status": run_status, "job_status": job_status},
                )
            )

        # 4. JobStore reports running while TestRun is still queued (ambiguous mid-transition)
        if run_status == "queued" and job_status == "running":
            issues.append(
                ReconciliationIssue(
                    kind="job_running_run_queued",
                    safe_to_repair=False,
                    summary="JobStore reports 'running' while TestRun is still 'queued'; manual investigation required.",
                    error_category="state_mismatch",
                    diagnostics={"run_status": run_status, "job_status": job_status},
                )
            )

        # 5. Celery reports FAILURE/REVOKED on a non-terminal run (only safe if lock is not actively held)
        if run_status in {"queued", "running"} and celery_state in {"FAILURE", "REVOKED"}:
            if lock_owner is None and not lingering_active:
                issues.append(
                    ReconciliationIssue(
                        kind="celery_task_failed",
                        safe_to_repair=True,
                        summary="Celery worker task failed/revoked while TestRun remained non-terminal.",
                        error_category="celery_worker_failure",
                        diagnostics={"celery_state": celery_state, "error": celery_err},
                    )
                )
            else:
                issues.append(
                    ReconciliationIssue(
                        kind="celery_task_failed",
                        safe_to_repair=False,
                        summary="Celery reported failure while an execution lock or lingering worker is still active.",
                        error_category="active_lock_protected",
                        diagnostics={"celery_state": celery_state, "lock_held": lock_owner is not None},
                    )
                )

        # 6. JobStore reports failed while TestRun is still running
        if run_status == "running" and job_status == "failed" and celery_state not in {"FAILURE", "REVOKED"}:
            if lock_owner is None and not lingering_active:
                issues.append(
                    ReconciliationIssue(
                        kind="job_failed_run_running",
                        safe_to_repair=True,
                        summary="JobStore reports 'failed' while TestRun is still 'running' with no active lock.",
                        error_category="worker_failure_desync",
                        diagnostics={"job_status": job_status},
                    )
                )

        # 7. Queued job that appears never to have been submitted past grace window
        if run_status == "queued" and job_status == "queued" and lock_owner is None:
            ref_time = _parse_iso_utc((job_data or {}).get("updated_at")) or _ensure_utc(run.created_at)
            age_seconds = (now - ref_time).total_seconds() if ref_time else 0.0
            explicitly_missing = celery_submitted is False or celery_state == "NOT_SUBMITTED"
            if explicitly_missing and age_seconds >= self._queued_submission_grace_seconds:
                issues.append(
                    ReconciliationIssue(
                        kind="job_queued_never_submitted",
                        safe_to_repair=True,
                        summary="Queued job has no submitted Celery task beyond submission grace period.",
                        error_category="dispatch_missing",
                        diagnostics={"age_seconds": round(age_seconds, 2)},
                    )
                )

        # 8. Running TestRun with no active lock and no lingering future past abandoned grace threshold
        if (
            run_status == "running"
            and lock_owner is None
            and not lingering_active
            and job_status != "failed"
            and celery_state not in {"FAILURE", "REVOKED"}
        ):
            ref_time = (
                _ensure_utc(run.started_at)
                or _parse_iso_utc((job_data or {}).get("updated_at"))
                or _ensure_utc(run.created_at)
            )
            age_seconds = (now - ref_time).total_seconds() if ref_time else 0.0
            if age_seconds >= self._abandoned_run_grace_seconds:
                issues.append(
                    ReconciliationIssue(
                        kind="abandoned_running_run",
                        safe_to_repair=True,
                        summary="Running TestRun has no active execution lock or worker beyond recovery threshold.",
                        error_category="worker_crash_abandoned",
                        diagnostics={"age_seconds": round(age_seconds, 2)},
                    )
                )

        return issues

    def _sync_job_record(
        self,
        *,
        job_id: str,
        test_run_id: str,
        existing_job: Optional[Dict[str, Any]],
        new_status: str,
        error_category: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> None:
        base = dict(existing_job or {})
        base_result = dict(base.get("result") or {})
        now_iso = datetime.now(timezone.utc).isoformat()
        updated_result = {
            **base_result,
            "job_id": job_id,
            "test_run_id": test_run_id,
            "status": new_status,
            "run_status": new_status,
            "reconciled": True,
            "reconciled_at": now_iso,
        }
        if error_category:
            updated_result["error_category"] = error_category
        if error_message:
            updated_result["error_message"] = error_message

        self._job_store.save_job(
            job_id,
            {
                **base,
                "job_id": job_id,
                "job_type": base.get("job_type") or "test_run",
                "status": new_status,
                "resource_id": test_run_id,
                "result": updated_result,
                "error": error_message if new_status == "failed" else None,
                "updated_at": now_iso,
            },
        )
        if new_status in _TERMINAL_JOB_STATUSES:
            self._job_store.clear_active_job("test_run", test_run_id, job_id)

    def _mark_run_failed(self, db: Session, run: TestRun, now: datetime) -> bool:
        """Atomically transition a non-terminal run to failed without overwriting cancelled/completed."""
        if run.status in _TERMINAL_RUN_STATUSES:
            return False
        started_utc = _ensure_utc(run.started_at)
        fin = max(started_utc, now) if started_utc else now
        values: Dict[str, Any] = {"status": "failed", "completed_at": fin}
        if run.started_at is None:
            values["started_at"] = now
        stmt = (
            update(TestRun)
            .where(
                TestRun.test_run_id == run.test_run_id,
                TestRun.status.in_(("queued", "running")),
            )
            .values(**values)
        )
        res = db.execute(stmt)
        db.commit()
        db.refresh(run)
        return bool(res.rowcount)

    def reconcile_test_run(
        self,
        db: Session,
        test_run_id: uuid.UUID,
        *,
        dry_run: bool = False,
        actor_id: str = "system:reconciler",
        extra_secrets: Optional[Sequence[str]] = None,
        now: Optional[datetime] = None,
    ) -> TestRunReconciliationResult:
        """Inspect and optionally repair lifecycle inconsistencies for one TestRun."""
        current_time = _ensure_utc(now) or datetime.now(timezone.utc)
        run = db.get(TestRun, test_run_id)
        if run is None:
            return TestRunReconciliationResult(
                test_run_id=test_run_id,
                action="skipped",
                error_message="Test run not found.",
            )

        run_id_str = str(test_run_id)
        run_status_before = run.status
        active_job_id = self._job_store.get_active_job("test_run", run_id_str)
        job_data = self._job_store.get_job(active_job_id) if active_job_id else None
        job_status_before = (job_data or {}).get("status")
        lock_key = f"{_LOCK_PREFIX}{run_id_str}"
        lock_owner = self._cache.get_lock_owner(lock_key)
        lingering_active = self._is_lingering_timeout_active(test_run_id)
        celery_info = self._lookup_celery_state(active_job_id)
        preserved_results = self._count_persisted_results(db, test_run_id)

        issues = self._detect_issues(
            run=run,
            active_job_id=active_job_id,
            job_data=job_data,
            lock_owner=lock_owner,
            lingering_active=lingering_active,
            celery_info=celery_info,
            now=current_time,
            extra_secrets=extra_secrets,
        )

        if not issues:
            return TestRunReconciliationResult(
                test_run_id=test_run_id,
                action="skipped",
                run_status_before=run_status_before,
                run_status_after=run_status_before,
                job_status_before=job_status_before,
                job_status_after=job_status_before,
                preserved_results_count=preserved_results,
            )

        has_manual = any(not i.safe_to_repair for i in issues)
        has_repairable = any(i.safe_to_repair for i in issues)

        if dry_run:
            return TestRunReconciliationResult(
                test_run_id=test_run_id,
                action="would_repair" if has_repairable else "manual_investigation",
                issues=issues,
                run_status_before=run_status_before,
                run_status_after=run_status_before,
                job_status_before=job_status_before,
                job_status_after=job_status_before,
                preserved_results_count=preserved_results,
            )

        repairs: List[str] = []
        job_status_after = job_status_before

        for issue in issues:
            if not issue.safe_to_repair:
                continue

            if issue.kind == "stale_execution_lock" and lock_owner is not None:
                # Ownership-aware release using the exact token observed above.
                released = self._cache.release_lock(lock_key, lock_owner)
                if released:
                    repairs.append("released_stale_lock")

            elif issue.kind == "stale_cancel_signal":
                sig_exec = issue.diagnostics.get("execution_id")
                if self._cache.clear_cancellation_signal(run_id_str, execution_id=sig_exec):
                    repairs.append("cleared_stale_cancel_signal")

            elif issue.kind == "run_cancelled_job_active":
                if active_job_id:
                    self._sync_job_record(
                        job_id=active_job_id,
                        test_run_id=run_id_str,
                        existing_job=job_data,
                        new_status="cancelled",
                        error_category="cancelled",
                    )
                    job_status_after = "cancelled"
                    repairs.append("synced_job_cancelled")

            elif issue.kind == "results_persisted_job_stale":
                if active_job_id:
                    self._sync_job_record(
                        job_id=active_job_id,
                        test_run_id=run_id_str,
                        existing_job=job_data,
                        new_status=run.status,
                    )
                    job_status_after = run.status
                    repairs.append(f"synced_job_{run.status}")

            elif issue.kind == "job_failed_run_running":
                self._mark_run_failed(db, run, current_time)
                if active_job_id:
                    self._job_store.clear_active_job("test_run", run_id_str, active_job_id)
                repairs.append("marked_run_failed_from_job")

            elif issue.kind == "celery_task_failed":
                diag_msg = self._sanitize_diag_message(
                    issue.diagnostics.get("error") or "Celery task failed or was revoked unexpectedly.",
                    extra_secrets,
                )
                self._mark_run_failed(db, run, current_time)
                if active_job_id:
                    self._sync_job_record(
                        job_id=active_job_id,
                        test_run_id=run_id_str,
                        existing_job=job_data,
                        new_status="failed",
                        error_category="celery_worker_failure",
                        error_message=diag_msg,
                    )
                    job_status_after = "failed"
                repairs.append("marked_run_failed_from_celery")

            elif issue.kind == "job_queued_never_submitted":
                msg = "Queued execution job was never submitted to Celery before recovery threshold."
                self._mark_run_failed(db, run, current_time)
                if active_job_id:
                    self._sync_job_record(
                        job_id=active_job_id,
                        test_run_id=run_id_str,
                        existing_job=job_data,
                        new_status="failed",
                        error_category="dispatch_missing",
                        error_message=msg,
                    )
                    job_status_after = "failed"
                repairs.append("marked_unsubmitted_job_failed")

            elif issue.kind == "abandoned_running_run":
                msg = "Running test run abandoned with no active execution lock or worker beyond recovery threshold."
                self._mark_run_failed(db, run, current_time)
                if active_job_id:
                    self._sync_job_record(
                        job_id=active_job_id,
                        test_run_id=run_id_str,
                        existing_job=job_data,
                        new_status="failed",
                        error_category="worker_crash_abandoned",
                        error_message=msg,
                    )
                    job_status_after = "failed"
                repairs.append("marked_abandoned_run_failed")

        action: ReconciliationAction
        if repairs:
            action = "repaired"
        elif has_manual:
            action = "manual_investigation"
        else:
            action = "skipped"

        log_audit_event(
            "EXECUTION_RECONCILED",
            actor_id=actor_id,
            resource_type="test_run",
            resource_id=run_id_str,
            outcome="success" if action == "repaired" else "skipped",
            metadata={
                "action": action,
                "issues": [i.kind for i in issues],
                "repairs_applied": repairs,
                "run_status_before": run_status_before,
                "run_status_after": run.status,
                "preserved_results_count": preserved_results,
            },
        )
        logger.info(
            "execution_reconciled",
            test_run_id=run_id_str,
            action=action,
            issues=[i.kind for i in issues],
            repairs_applied=repairs,
            preserved_results_count=preserved_results,
        )

        return TestRunReconciliationResult(
            test_run_id=test_run_id,
            action=action,
            issues=issues,
            repairs_applied=repairs,
            run_status_before=run_status_before,
            run_status_after=run.status,
            job_status_before=job_status_before,
            job_status_after=job_status_after,
            preserved_results_count=preserved_results,
        )

    def reconcile_batch(
        self,
        db: Session,
        *,
        test_run_ids: Optional[Sequence[uuid.UUID]] = None,
        limit: int = 50,
        dry_run: bool = False,
        actor_id: str = "system:reconciler",
        extra_secrets: Optional[Sequence[str]] = None,
        now: Optional[datetime] = None,
    ) -> ReconciliationSummary:
        """
        Reconcile a bounded batch of TestRuns with per-record exception isolation.

        Intended for future scheduled maintenance tasks (Celery Beat is NOT configured in Phase 4.4).
        """
        bounded_limit = max(1, min(int(limit), 500))
        if test_run_ids is not None:
            candidate_ids = list(test_run_ids)[:bounded_limit]
        else:
            stmt = (
                select(TestRun.test_run_id)
                .order_by(TestRun.created_at.desc())
                .limit(bounded_limit)
            )
            candidate_ids = list(db.execute(stmt).scalars().all())

        inspected = 0
        repaired = 0
        skipped = 0
        failed = 0
        manual = 0
        items: List[TestRunReconciliationResult] = []

        for rid in candidate_ids:
            inspected += 1
            try:
                res = self.reconcile_test_run(
                    db,
                    rid,
                    dry_run=dry_run,
                    actor_id=actor_id,
                    extra_secrets=extra_secrets,
                    now=now,
                )
                items.append(res)
                if res.action in ("repaired", "would_repair"):
                    repaired += 1
                elif res.action == "manual_investigation":
                    manual += 1
                elif res.action == "failed":
                    failed += 1
                else:
                    skipped += 1
            except Exception as exc:
                try:
                    db.rollback()
                except Exception:
                    pass
                failed += 1
                safe_err = self._sanitize_diag_message(str(exc), extra_secrets) or type(exc).__name__
                logger.error(
                    "execution_reconciliation_item_failed",
                    test_run_id=str(rid),
                    error_type=type(exc).__name__,
                )
                items.append(
                    TestRunReconciliationResult(
                        test_run_id=rid,
                        action="failed",
                        error_message=safe_err,
                    )
                )

        return ReconciliationSummary(
            dry_run=dry_run,
            inspected=inspected,
            repaired=repaired,
            skipped=skipped,
            failed=failed,
            manual_investigation=manual,
            items=items,
        )
