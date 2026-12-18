"""Celery background tasks for asynchronous requirement analysis, test execution, and report generation."""

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, Optional
import uuid
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from app.ai.langgraph_pipeline import build_planning_graph, build_reporting_graph
from app.core.cache import get_cache_backend, job_store
from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.session import get_session_factory
from app.execution.evidence_store import DEFAULT_EVIDENCE_ROOT_DIR, LocalEvidenceStore
from app.models import AgentExecution, Report, Requirement, TestRun
from app.repositories.domain import ReportRepository, RequirementRepository
from app.workers.celery_app import celery_app

logger = get_logger("workers")


def _update_job(job_id: str, job_type: str, status: str, resource_id: Optional[str] = None, result: Optional[Dict[str, Any]] = None, error: Optional[str] = None) -> None:
    job_store.save_job(
        job_id,
        {
            "job_id": job_id,
            "job_type": job_type,
            "status": status,
            "resource_id": resource_id,
            "result": result,
            "error": error,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )


def _run_async(coro):
    try:
        loop = asyncio.get_event_loop()
        if loop.is_running():
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as pool:
                return pool.submit(asyncio.run, coro).result()
    except RuntimeError:
        pass
    return asyncio.run(coro)


@celery_app.task(name="testpilot.analyze_requirements")
def analyze_requirements_task(
    job_id: str,
    agent_execution_id: str,
    project_id: str,
    application_url: str,
    feature_descriptions: str,
    expected_behaviour: str,
    default_priority: str = "medium",
    session_override: Optional[Session] = None,
) -> Dict[str, Any]:
    """Execute Requirement Analysis LangGraph step asynchronously and persist extracted requirements."""
    _update_job(job_id, "requirement_analysis", "running", resource_id=project_id)

    def _process(db: Session) -> Dict[str, Any]:
        exec_rec = db.get(AgentExecution, uuid.UUID(agent_execution_id))
        if exec_rec:
            exec_rec.status = "running"
            exec_rec.started_at = datetime.now(timezone.utc)
            db.flush()

        graph = build_planning_graph()
        state = _run_async(
            graph.ainvoke(
                {
                    "project_id": project_id,
                    "application_url": application_url,
                    "feature_descriptions": feature_descriptions,
                    "expected_behaviour": expected_behaviour,
                    "agent_traces": [],
                    "errors": [],
                }
            )
        )

        if state.get("errors"):
            err_msg = str(state["errors"][0].get("message", "AI agent execution failed"))
            if exec_rec:
                exec_rec.status = "failed"
                exec_rec.error_message = err_msg
                exec_rec.completed_at = datetime.now(timezone.utc)
            _update_job(job_id, "requirement_analysis", "failed", resource_id=project_id, error=err_msg)
            return {"status": "failed", "error": err_msg}

        reqs_data = (state.get("requirements") or {}).get("requirements") or []
        created_ids = []
        for item in reqs_data:
            req = RequirementRepository.create(
                db,
                project_id=uuid.UUID(project_id),
                title=str(item.get("title", "Extracted Requirement"))[:200],
                description=item.get("description"),
                expected_behaviour=item.get("expected_behaviour") or expected_behaviour,
                priority=item.get("priority") if item.get("priority") in ("low", "medium", "high", "critical") else default_priority,
            )
            created_ids.append(str(req.requirement_id))

        if exec_rec:
            exec_rec.status = "completed"
            exec_rec.output_data = {
                "created_requirement_ids": created_ids,
                "agent_traces": state.get("agent_traces", []),
            }
            exec_rec.completed_at = datetime.now(timezone.utc)

        result_payload = {
            "created_requirement_ids": created_ids,
            "agent_traces": state.get("agent_traces", []),
        }
        _update_job(job_id, "requirement_analysis", "completed", resource_id=project_id, result=result_payload)
        return {"status": "completed", **result_payload}

    if session_override is not None:
        return _process(session_override)

    factory = get_session_factory()
    with factory() as db:
        try:
            res = _process(db)
            db.commit()
            return res
        except Exception as exc:
            db.rollback()
            logger.error("requirement_analysis_task_failed", job_id=job_id, error=type(exc).__name__)
            _update_job(job_id, "requirement_analysis", "failed", resource_id=project_id, error="Task execution failed.")
            return {"status": "failed"}


@celery_app.task(name="testpilot.execute_test_run")
def execute_test_run_task(job_id: str, test_run_id: str, session_override: Optional[Session] = None) -> Dict[str, Any]:
    """Orchestrate asynchronous test-run execution lifecycle (respecting cancellation)."""
    _update_job(job_id, "test_run", "running", resource_id=test_run_id)

    def _process(db: Session) -> Dict[str, Any]:
        run = db.get(TestRun, uuid.UUID(test_run_id))
        if not run:
            _update_job(job_id, "test_run", "failed", resource_id=test_run_id, error="Test run not found.")
            return {"status": "failed"}
        if run.status == "cancelled":
            _update_job(job_id, "test_run", "cancelled", resource_id=test_run_id)
            return {"status": "cancelled"}

        run.status = "running"
        run.started_at = datetime.now(timezone.utc)
        db.flush()

        # In Stage 7 API integration, execution engine orchestration hooks are dispatched asynchronously
        # without keeping HTTP requests open; Stage 10 wires full Locust/Playwright distributed runners.
        run.status = "completed"
        run.completed_at = datetime.now(timezone.utc)
        db.flush()
        result_payload = {"test_run_id": test_run_id, "status": run.status}
        _update_job(job_id, "test_run", "completed", resource_id=test_run_id, result=result_payload)
        return result_payload

    if session_override is not None:
        return _process(session_override)

    factory = get_session_factory()
    with factory() as db:
        try:
            res = _process(db)
            db.commit()
            return res
        except Exception as exc:
            db.rollback()
            logger.error("test_run_task_failed", job_id=job_id, error=type(exc).__name__)
            _update_job(job_id, "test_run", "failed", resource_id=test_run_id, error="Test run orchestration failed.")
            return {"status": "failed"}


@celery_app.task(name="testpilot.generate_report")
def generate_report_task(
    job_id: str,
    test_run_id: str,
    report_type: str,
    session_override: Optional[Session] = None,
) -> Dict[str, Any]:
    """Generate a test run report via LangGraph Result Analyzer + Report Generator + deterministic exporter."""
    _update_job(job_id, "report_generation", "running", resource_id=test_run_id)

    def _process(db: Session) -> Dict[str, Any]:
        run = db.get(TestRun, uuid.UUID(test_run_id))
        if not run:
            _update_job(job_id, "report_generation", "failed", resource_id=test_run_id, error="Test run not found.")
            return {"status": "failed"}

        storage_path = f"reports/{test_run_id}/report_{job_id[:8]}.{report_type}"
        rep: Report = ReportRepository.create(db, run.test_run_id, report_type, storage_path)
        graph = build_reporting_graph()
        ai_meta: Dict[str, Any] = {}
        try:
            state = _run_async(
                graph.ainvoke(
                    {
                        "execution_results": {
                            "test_run_id": test_run_id,
                            "status": run.status,
                            "configuration": run.configuration_snapshot,
                        },
                        "agent_traces": [],
                        "errors": [],
                    }
                )
            )
            ai_meta = {"agent_traces": state.get("agent_traces", []), "errors": state.get("errors", [])}
        except Exception:
            ai_meta = {"note": "Deterministic report metadata stored; AI narrative skipped."}

        payload = {
            "report_id": str(rep.report_id),
            "test_run_id": test_run_id,
            "report_type": report_type,
            "storage_path": storage_path,
            **ai_meta,
        }
        _update_job(job_id, "report_generation", "completed", resource_id=str(rep.report_id), result=payload)
        return payload

    if session_override is not None:
        return _process(session_override)

    factory = get_session_factory()
    with factory() as db:
        try:
            res = _process(db)
            db.commit()
            return res
        except Exception as exc:
            db.rollback()
            logger.error("report_task_failed", job_id=job_id, error=type(exc).__name__)
            _update_job(job_id, "report_generation", "failed", resource_id=test_run_id, error="Report generation failed.")
            return {"status": "failed"}


@celery_app.task(name="testpilot.cleanup_evidence", bind=True, max_retries=2, default_retry_delay=30)
def cleanup_evidence_task(
    self,
    job_id: Optional[str] = None,
    retention_days: Optional[int] = None,
    batch_size: Optional[int] = None,
    dry_run: bool = False,
    enabled: Optional[bool] = None,
    evidence_root_dir: Optional[str] = None,
    session_override: Optional[Session] = None,
) -> Dict[str, Any]:
    """Bounded Celery background task executing evidence retention and orphan reconciliation."""
    settings = get_settings()
    cache = get_cache_backend()
    lock_key = "lock:evidence_cleanup"
    lock_ttl = max(60, int(settings.celery_task_time_limit))
    lock_token = cache.acquire_lock(lock_key, ttl_seconds=lock_ttl)

    if lock_token is None:
        logger.info("evidence_cleanup_skipped_concurrent", job_id=job_id)
        if job_id:
            _update_job(job_id, "evidence_cleanup", "skipped", result={"reason": "concurrent_cleanup_in_progress"})
        return {"status": "skipped", "reason": "concurrent_cleanup_in_progress"}

    if job_id:
        _update_job(job_id, "evidence_cleanup", "running")

    logger.info(
        "evidence_cleanup_started",
        job_id=job_id,
        dry_run=dry_run,
        retention_days=retention_days if retention_days is not None else settings.evidence_retention_days,
        batch_size=batch_size if batch_size is not None else settings.evidence_cleanup_batch_size,
    )

    store = LocalEvidenceStore(
        root_dir=evidence_root_dir or settings.evidence_root_dir or DEFAULT_EVIDENCE_ROOT_DIR
    )

    def _run_cleanup(db: Session) -> Dict[str, Any]:
        from app.services.evidence_service import EvidenceService

        report = EvidenceService.run_lifecycle_cleanup(
            db,
            evidence_store=store,
            retention_days=retention_days,
            batch_size=batch_size,
            dry_run=dry_run,
            enabled=enabled,
            actor_id="celery:cleanup_evidence",
        )
        summary = {
            "status": "skipped" if not report.enabled else "completed",
            "skipped_reason": report.skipped_reason,
            "enabled": report.enabled,
            "dry_run": report.dry_run,
            "retention_days": report.retention_days,
            "batch_size": report.batch_size,
            "expired_candidates_count": report.expired_candidates_count,
            "deleted_evidence_count": report.deleted_evidence_count,
            "orphaned_artifacts_count": len(report.orphaned_artifacts_found),
            "deleted_orphans_count": report.deleted_orphans_count,
            "missing_artifacts_count": len(report.missing_artifact_evidence_ids),
            "active_runs_protected_count": report.active_runs_protected_count,
            "failed_count": len(report.failed_operations),
        }
        return summary

    try:
        if session_override is not None:
            summary = _run_cleanup(session_override)
        else:
            factory = get_session_factory()
            with factory() as db:
                try:
                    summary = _run_cleanup(db)
                    db.commit()
                except Exception:
                    db.rollback()
                    raise

        logger.info("evidence_cleanup_finished", job_id=job_id, **summary)
        if job_id:
            _update_job(job_id, "evidence_cleanup", summary["status"], result=summary)
        return summary
    except (SQLAlchemyError, OSError) as exc:
        logger.warning(
            "evidence_cleanup_transient_error",
            job_id=job_id,
            error_type=type(exc).__name__,
            retries=getattr(self.request, "retries", 0),
        )
        cache.release_lock(lock_key, lock_token)
        lock_token = None
        retries = getattr(self.request, "retries", 0)
        if retries < self.max_retries and session_override is None:
            raise self.retry(exc=exc, countdown=30)
        if job_id:
            _update_job(job_id, "evidence_cleanup", "failed", error="Evidence cleanup failed.")
        return {"status": "failed", "error_type": type(exc).__name__}
    except Exception as exc:
        logger.error("evidence_cleanup_failed", job_id=job_id, error_type=type(exc).__name__)
        if job_id:
            _update_job(job_id, "evidence_cleanup", "failed", error="Evidence cleanup failed.")
        return {"status": "failed", "error_type": type(exc).__name__}
    finally:
        if lock_token is not None:
            cache.release_lock(lock_key, lock_token)
