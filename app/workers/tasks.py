"""Celery background tasks for asynchronous requirement analysis, test execution, and report generation."""

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, Optional
import uuid
from sqlalchemy.exc import InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from app.ai.langgraph_pipeline import build_planning_graph, build_reporting_graph
from app.core.cache import get_cache_backend, job_store
from app.core.config import get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.logging import correlation_id_ctx, get_logger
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


def _build_default_orchestration_service():
    """Lazily construct ExecutionOrchestrationService without importing Locust or Playwright eagerly."""
    from app.execution.locust_engine import register_locust_engine
    from app.execution.manager import ExecutionManager
    from app.execution.playwright_engine import register_playwright_engine
    from app.services.execution_orchestration_service import ExecutionOrchestrationService

    manager = ExecutionManager()
    register_locust_engine(manager)
    register_playwright_engine(manager)
    return ExecutionOrchestrationService(manager)


def _map_execution_status_to_job_status(exec_status_value: str) -> str:
    """Explicit mapping from ExecutionStatus values to JobStore statuses."""
    allowed = {"queued", "running", "completed", "partial", "failed", "cancelled"}
    return exec_status_value if exec_status_value in allowed else "failed"


@celery_app.task(name="testpilot.execute_test_run", bind=True, max_retries=2, default_retry_delay=10)
def execute_test_run_task(
    self,
    job_id: str,
    test_run_id: str,
    correlation_id: Optional[str] = None,
    execution_timeout_seconds: Optional[float] = None,
    target_base_url: Optional[str] = None,
    session_override: Optional[Session] = None,
    orchestration_service_override: Optional[Any] = None,
    evidence_store_override: Optional[Any] = None,
    allow_retry_with_override: bool = False,
) -> Dict[str, Any]:
    """
    Execute a TestRun asynchronously via ExecutionOrchestrationService.

    Accepts JSON-serializable identifiers/parameters only (overrides exist solely for unit tests).
    Transient pre-execution DB connectivity errors are retryable; already-started runs are NEVER
    blindly retried to avoid duplicate test execution.
    """
    from app.services.evidence_service import sanitize_text_secrets

    eff_corr_id = correlation_id or correlation_id_ctx.get("-")
    if eff_corr_id == "-":
        eff_corr_id = job_id
    corr_token = correlation_id_ctx.set(eff_corr_id)

    try:
        try:
            run_uuid = uuid.UUID(str(test_run_id))
        except (ValueError, TypeError):
            err_msg = "Invalid test_run_id format."
            result_payload = {
                "job_id": job_id,
                "test_run_id": str(test_run_id),
                "correlation_id": eff_corr_id,
                "status": "failed",
                "error_category": "invalid_request",
                "error_message": err_msg,
            }
            _update_job(job_id, "test_run", "failed", resource_id=str(test_run_id), result=result_payload, error=err_msg)
            job_store.clear_active_job("test_run", str(test_run_id), job_id)
            return result_payload

        owns_session = session_override is None
        db: Optional[Session] = None
        run_may_have_started = False

        try:
            db = session_override if session_override is not None else get_session_factory()()
            run = db.get(TestRun, run_uuid)
            if not run:
                err_msg = "Test run not found."
                result_payload = {
                    "job_id": job_id,
                    "test_run_id": test_run_id,
                    "correlation_id": eff_corr_id,
                    "status": "failed",
                    "error_category": "test_run_not_found",
                    "error_message": err_msg,
                }
                _update_job(job_id, "test_run", "failed", resource_id=test_run_id, result=result_payload, error=err_msg)
                job_store.clear_active_job("test_run", test_run_id, job_id)
                return result_payload

            if run.status == "cancelled":
                result_payload = {
                    "job_id": job_id,
                    "test_run_id": test_run_id,
                    "correlation_id": eff_corr_id,
                    "status": "cancelled",
                    "run_status": "cancelled",
                    "error_category": "cancelled",
                }
                _update_job(job_id, "test_run", "cancelled", resource_id=test_run_id, result=result_payload)
                job_store.clear_active_job("test_run", test_run_id, job_id)
                return result_payload

            if run.status in {"completed", "failed"}:
                result_payload = {
                    "job_id": job_id,
                    "test_run_id": test_run_id,
                    "correlation_id": eff_corr_id,
                    "status": run.status,
                    "run_status": run.status,
                    "skipped_reason": "already_terminal",
                }
                _update_job(job_id, "test_run", run.status, resource_id=test_run_id, result=result_payload)
                job_store.clear_active_job("test_run", test_run_id, job_id)
                return result_payload

            if run.status == "running":
                logger.info("test_run_task_duplicate_skipped", job_id=job_id, test_run_id=test_run_id)
                result_payload = {
                    "job_id": job_id,
                    "test_run_id": test_run_id,
                    "correlation_id": eff_corr_id,
                    "status": "running",
                    "run_status": "running",
                    "skipped_reason": "already_running",
                }
                return result_payload

            settings = get_settings()
            ev_store = evidence_store_override or LocalEvidenceStore(
                root_dir=settings.evidence_root_dir or DEFAULT_EVIDENCE_ROOT_DIR
            )
            orchestrator = orchestration_service_override or _build_default_orchestration_service()

            _update_job(job_id, "test_run", "running", resource_id=test_run_id)
            logger.info("test_run_task_started", job_id=job_id, test_run_id=test_run_id, correlation_id=eff_corr_id)

            run_may_have_started = True
            outcome = orchestrator.orchestrate_test_run(
                db,
                test_run_id=run_uuid,
                target_base_url=target_base_url,
                evidence_store=ev_store,
                execution_timeout_seconds=execution_timeout_seconds,
                correlation_id=eff_corr_id,
            )

            job_status = _map_execution_status_to_job_status(outcome.final_status.value)
            result_payload = {
                "job_id": job_id,
                "test_run_id": test_run_id,
                "execution_id": outcome.execution_id,
                "correlation_id": outcome.correlation_id,
                "status": job_status,
                "run_status": outcome.run_status,
                "engines_used": [e.value for e in outcome.engines_used],
                "duration_ms": outcome.duration_ms,
                "error_category": outcome.error_category,
                "error_message": outcome.error_message,
            }
            _update_job(
                job_id,
                "test_run",
                job_status,
                resource_id=test_run_id,
                result=result_payload,
                error=outcome.error_message if job_status == "failed" else None,
            )
            job_store.clear_active_job("test_run", test_run_id, job_id)
            logger.info(
                "test_run_task_finished",
                job_id=job_id,
                test_run_id=test_run_id,
                status=job_status,
                run_status=outcome.run_status,
                duration_ms=outcome.duration_ms,
            )
            return result_payload

        except ConflictError as exc:
            if db is not None:
                try:
                    db.rollback()
                except Exception:
                    pass
            if exc.code == "TEST_RUN_CANCELLED":
                result_payload = {
                    "job_id": job_id,
                    "test_run_id": test_run_id,
                    "correlation_id": eff_corr_id,
                    "status": "cancelled",
                    "run_status": "cancelled",
                    "error_category": "cancelled",
                }
                _update_job(job_id, "test_run", "cancelled", resource_id=test_run_id, result=result_payload)
                job_store.clear_active_job("test_run", test_run_id, job_id)
                return result_payload
            if exc.code == "TEST_RUN_ALREADY_RUNNING":
                logger.info("test_run_task_duplicate_conflict", job_id=job_id, test_run_id=test_run_id)
                return {
                    "job_id": job_id,
                    "test_run_id": test_run_id,
                    "correlation_id": eff_corr_id,
                    "status": "running",
                    "skipped_reason": "already_running",
                }
            safe_err = sanitize_text_secrets(str(exc))
            result_payload = {
                "job_id": job_id,
                "test_run_id": test_run_id,
                "correlation_id": eff_corr_id,
                "status": "failed",
                "error_category": "state_conflict",
                "error_message": safe_err,
            }
            _update_job(job_id, "test_run", "failed", resource_id=test_run_id, result=result_payload, error=safe_err)
            job_store.clear_active_job("test_run", test_run_id, job_id)
            return result_payload

        except (OperationalError, InterfaceError) as exc:
            if db is not None:
                try:
                    db.rollback()
                except Exception:
                    pass
            retries = getattr(self.request, "retries", 0)
            max_retries = getattr(self, "max_retries", 0)
            # Only retry transient DB errors BEFORE execution started; never duplicate an active run.
            if not run_may_have_started and retries < max_retries and (session_override is None or allow_retry_with_override):
                _update_job(
                    job_id,
                    "test_run",
                    "queued",
                    resource_id=test_run_id,
                    result={"job_id": job_id, "test_run_id": test_run_id, "retry_attempt": retries + 1},
                )
                logger.warning(
                    "test_run_task_retrying_transient_db",
                    job_id=job_id,
                    test_run_id=test_run_id,
                    retries=retries,
                    error_type=type(exc).__name__,
                )
                raise self.retry(exc=exc, countdown=10)

            err_msg = "Database unavailable during test run execution."
            result_payload = {
                "job_id": job_id,
                "test_run_id": test_run_id,
                "correlation_id": eff_corr_id,
                "status": "failed",
                "error_category": "database_unavailable",
                "error_message": err_msg,
                "retries_exhausted": (not run_may_have_started and retries >= max_retries),
            }
            _update_job(job_id, "test_run", "failed", resource_id=test_run_id, result=result_payload, error=err_msg)
            job_store.clear_active_job("test_run", test_run_id, job_id)
            logger.error("test_run_task_db_unavailable", job_id=job_id, test_run_id=test_run_id, error_type=type(exc).__name__)
            return result_payload

        except AppError as exc:
            if db is not None:
                try:
                    db.rollback()
                except Exception:
                    pass
            safe_err = sanitize_text_secrets(exc.message)
            result_payload = {
                "job_id": job_id,
                "test_run_id": test_run_id,
                "correlation_id": eff_corr_id,
                "status": "failed",
                "error_category": exc.code.lower(),
                "error_message": safe_err,
            }
            _update_job(job_id, "test_run", "failed", resource_id=test_run_id, result=result_payload, error=safe_err)
            job_store.clear_active_job("test_run", test_run_id, job_id)
            logger.error("test_run_task_app_error", job_id=job_id, test_run_id=test_run_id, error_code=exc.code)
            return result_payload

        except Exception as exc:
            if db is not None:
                try:
                    db.rollback()
                except Exception:
                    pass
            safe_err = sanitize_text_secrets(str(exc))
            err_code = getattr(exc, "error_code", None)
            err_cat = str(err_code).lower() if err_code else "worker_exception"
            result_payload = {
                "job_id": job_id,
                "test_run_id": test_run_id,
                "correlation_id": eff_corr_id,
                "status": "failed",
                "error_category": err_cat,
                "error_message": safe_err or "Test run orchestration failed.",
            }
            _update_job(
                job_id,
                "test_run",
                "failed",
                resource_id=test_run_id,
                result=result_payload,
                error=result_payload["error_message"],
            )
            job_store.clear_active_job("test_run", test_run_id, job_id)
            logger.error("test_run_task_failed", job_id=job_id, test_run_id=test_run_id, error=type(exc).__name__)
            return result_payload

        finally:
            if db is not None and owns_session:
                try:
                    db.close()
                except Exception:
                    pass
    finally:
        correlation_id_ctx.reset(corr_token)


@celery_app.task(name="testpilot.generate_report")
def generate_report_task(
    job_id: str,
    test_run_id: str,
    report_type: str,
    baseline_run_id: Optional[str] = None,
    bottleneck_thresholds: Optional[Dict[str, Any]] = None,
    regression_thresholds: Optional[Dict[str, Any]] = None,
    session_override: Optional[Session] = None,
) -> Dict[str, Any]:
    """Generate a test run report combining deterministic execution intelligence with optional AI narrative."""
    from app.schemas.analytics import BottleneckThresholds, RegressionThresholds
    from app.services.report_intelligence_service import ReportIntelligenceService

    _update_job(job_id, "report_generation", "running", resource_id=test_run_id)

    def _process(db: Session) -> Dict[str, Any]:
        run = db.get(TestRun, uuid.UUID(test_run_id))
        if not run:
            _update_job(job_id, "report_generation", "failed", resource_id=test_run_id, error="Test run not found.")
            return {"status": "failed"}

        storage_path = f"reports/{test_run_id}/report_{job_id[:8]}.{report_type}"
        existing_rep = ReportRepository.get_by_run_and_storage_path(db, run.test_run_id, storage_path)
        if existing_rep is not None and existing_rep.intelligence_snapshot is not None:
            persisted_intel = ReportIntelligenceService.load_persisted_snapshot(existing_rep)
            payload = {
                "report_id": str(existing_rep.report_id),
                "test_run_id": test_run_id,
                "baseline_run_id": str(persisted_intel.baseline_run_id) if persisted_intel.baseline_run_id else None,
                "report_type": existing_rep.report_type,
                "storage_path": existing_rep.storage_path,
                "schema_version": existing_rep.intelligence_schema_version,
                "intelligence": persisted_intel.model_dump(mode="json"),
                "deduplicated": True,
            }
            _update_job(job_id, "report_generation", "completed", resource_id=str(existing_rep.report_id), result=payload)
            return payload

        base_uuid = uuid.UUID(baseline_run_id) if baseline_run_id else None
        bn_cfg = BottleneckThresholds(**bottleneck_thresholds) if bottleneck_thresholds else None
        rg_cfg = RegressionThresholds(**regression_thresholds) if regression_thresholds else None

        # Compute deterministic intelligence FIRST so AI never invents or alters metrics
        intelligence = ReportIntelligenceService.build_intelligence_for_worker(
            db,
            run=run,
            baseline_run_id=base_uuid,
            bottleneck_thresholds=bn_cfg,
            regression_thresholds=rg_cfg,
        )
        intelligence_dict = intelligence.model_dump(mode="json")

        graph = build_reporting_graph()
        ai_meta: Dict[str, Any] = {}
        narrative_status = "skipped"
        try:
            state = _run_async(
                graph.ainvoke(
                    {
                        "execution_results": {
                            "test_run_id": test_run_id,
                            "status": run.status,
                            "configuration": run.configuration_snapshot,
                            "intelligence": intelligence_dict,
                        },
                        "agent_traces": [],
                        "errors": [],
                    }
                )
            )
            if state.get("errors"):
                narrative_status = "failed"
            else:
                narrative_status = "completed"
            ai_meta = {
                "agent_traces": state.get("agent_traces", []),
                "errors": state.get("errors", []),
            }
        except Exception:
            narrative_status = "skipped"
            ai_meta = {"note": "Deterministic report intelligence stored; AI narrative skipped."}

        validated_snapshot, schema_ver, gen_at = ReportIntelligenceService.validate_snapshot_for_persistence(
            intelligence,
            ai_narrative_status=narrative_status,
        )

        if existing_rep is not None:
            rep = ReportRepository.save_intelligence_snapshot(
                db,
                existing_rep,
                intelligence_snapshot=validated_snapshot,
                intelligence_schema_version=schema_ver,
                intelligence_generated_at=gen_at,
            )
        else:
            rep = ReportRepository.create(
                db,
                run.test_run_id,
                report_type,
                storage_path,
                intelligence_snapshot=validated_snapshot,
                intelligence_schema_version=schema_ver,
                intelligence_generated_at=gen_at,
            )

        payload = {
            "report_id": str(rep.report_id),
            "test_run_id": test_run_id,
            "baseline_run_id": baseline_run_id,
            "report_type": report_type,
            "storage_path": storage_path,
            "schema_version": schema_ver,
            "intelligence": validated_snapshot,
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


@celery_app.task(name="testpilot.export_report")
def export_report_task(
    job_id: str,
    export_id: str,
    report_id: str,
    export_format: str,
    session_override: Optional[Session] = None,
    export_store_override: Optional[Any] = None,
) -> Dict[str, Any]:
    """Generate a PDF/HTML export artifact asynchronously from persisted report intelligence."""
    from app.services.report_export_service import (
        DEFAULT_EXPORT_ROOT_DIR,
        LocalReportExportStore,
        ReportExportService,
    )

    _update_job(job_id, "report_export", "running", resource_id=export_id)
    store = export_store_override or LocalReportExportStore(root_dir=DEFAULT_EXPORT_ROOT_DIR)

    def _run(db: Session) -> Dict[str, Any]:
        exp = ReportExportService.execute_export(
            db,
            export_id=uuid.UUID(export_id),
            export_store=store,
        )
        payload = {
            "export_id": str(exp.export_id),
            "report_id": str(exp.report_id),
            "export_format": exp.export_format,
            "mime_type": exp.mime_type,
            "file_size_bytes": exp.file_size_bytes,
            "status": exp.status,
        }
        _update_job(job_id, "report_export", "completed", resource_id=str(exp.export_id), result=payload)
        return payload

    if session_override is not None:
        try:
            return _run(session_override)
        except Exception as exc:
            _update_job(job_id, "report_export", "failed", resource_id=export_id, error=type(exc).__name__)
            return {"status": "failed", "export_id": export_id, "error_category": type(exc).__name__}

    factory = get_session_factory()
    with factory() as db:
        try:
            return _run(db)
        except Exception as exc:
            logger.error("report_export_task_failed", job_id=job_id, export_id=export_id, error=type(exc).__name__)
            _update_job(job_id, "report_export", "failed", resource_id=export_id, error="Report export failed.")
            return {"status": "failed", "export_id": export_id, "error_category": type(exc).__name__}


@celery_app.task(name="testpilot.cleanup_report_exports", bind=True, max_retries=2, default_retry_delay=30)
def cleanup_report_exports_task(
    self,
    job_id: Optional[str] = None,
    retention_days: Optional[int] = None,
    batch_size: Optional[int] = None,
    dry_run: bool = False,
    enabled: Optional[bool] = None,
    export_root_dir: Optional[str] = None,
    require_distributed_lock: bool = False,
    session_override: Optional[Session] = None,
) -> Dict[str, Any]:
    """Bounded Celery background task executing report export retention and reconciliation."""
    from app.services.report_export_service import (
        DEFAULT_EXPORT_ROOT_DIR,
        LocalReportExportStore,
        ReportExportLifecycleService,
    )

    settings = get_settings()
    cache = get_cache_backend()
    lock_key = "lock:report_export_cleanup"
    lock_ttl = max(60, int(settings.celery_task_time_limit))
    try:
        lock_token = cache.acquire_lock(
            lock_key,
            ttl_seconds=lock_ttl,
            require_distributed=require_distributed_lock,
        )
    except RuntimeError:
        if job_id:
            _update_job(job_id, "report_export_cleanup", "failed", error="Distributed lock backend unavailable.")
        return {"status": "failed", "reason": "distributed_lock_unavailable"}

    if lock_token is None:
        if job_id:
            _update_job(job_id, "report_export_cleanup", "skipped", result={"reason": "concurrent_cleanup_in_progress"})
        return {"status": "skipped", "reason": "concurrent_cleanup_in_progress"}

    if job_id:
        _update_job(job_id, "report_export_cleanup", "running")

    store = LocalReportExportStore(root_dir=export_root_dir or settings.report_export_root_dir or DEFAULT_EXPORT_ROOT_DIR)

    def _run_cleanup(db: Session) -> Dict[str, Any]:
        report = ReportExportLifecycleService.run_cleanup_and_reconciliation(
            db,
            export_store=store,
            retention_days=retention_days,
            batch_size=batch_size,
            dry_run=dry_run,
            enabled=enabled,
            actor_id="celery:cleanup_report_exports",
        )
        return {
            "status": "skipped" if not report.enabled else "completed",
            "skipped_reason": report.skipped_reason,
            "enabled": report.enabled,
            "dry_run": report.dry_run,
            "retention_days": report.retention_days,
            "batch_size": report.batch_size,
            "inspected_count": report.inspected_count,
            "expired_count": report.expired_count,
            "deleted_artifacts_count": report.deleted_artifacts_count,
            "orphaned_artifacts_count": len(report.orphaned_artifacts_found),
            "missing_artifacts_count": len(report.missing_artifact_export_ids),
            "size_mismatches_count": len(report.size_mismatch_export_ids),
            "stale_queued_count": len(report.stale_queued_export_ids),
            "stale_running_count": len(report.stale_running_export_ids),
            "active_exports_protected_count": report.active_exports_protected_count,
            "failed_count": len(report.failed_operations),
        }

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

        if job_id:
            _update_job(job_id, "report_export_cleanup", summary["status"], result=summary)
        return summary
    except (SQLAlchemyError, OSError) as exc:
        cache.release_lock(lock_key, lock_token)
        lock_token = None
        retries = getattr(self.request, "retries", 0)
        if retries < self.max_retries and session_override is None:
            raise self.retry(exc=exc, countdown=30)
        if job_id:
            _update_job(job_id, "report_export_cleanup", "failed", error="Report export cleanup failed.")
        return {"status": "failed", "error_type": type(exc).__name__}
    except Exception as exc:
        logger.error("report_export_cleanup_failed", job_id=job_id, error_type=type(exc).__name__)
        if job_id:
            _update_job(job_id, "report_export_cleanup", "failed", error="Report export cleanup failed.")
        return {"status": "failed", "error_type": type(exc).__name__}
    finally:
        if lock_token is not None:
            cache.release_lock(lock_key, lock_token)


@celery_app.task(name="testpilot.execute_security_assessment", bind=True, max_retries=2, default_retry_delay=10)
def execute_security_assessment_task(
    self,
    job_id: str,
    assessment_id: str,
    correlation_id: Optional[str] = None,
    session_override: Optional[Session] = None,
    require_distributed_controls: bool = False,
) -> Dict[str, Any]:
    """
    Execute the SecurityAssessment lifecycle shell (Phase 5.3 — no vulnerability scanners yet).

    Enforces atomic claim, active TargetAuthorization revalidation, concurrency slot ownership,
    cross-process cancellation signal checking, and clean JobStore synchronization.
    """
    from app.models import SecurityAssessment
    from app.services.security_assessment_service import SecurityAssessmentService
    from app.services.target_authorization_service import TargetAuthorizationService

    eff_corr = correlation_id or job_id
    corr_token = correlation_id_ctx.set(eff_corr)
    owns_session = session_override is None
    db: Optional[Session] = None
    slot_handle: Optional[str] = None
    cache = get_cache_backend()
    try:
        try:
            a_uuid = uuid.UUID(str(assessment_id))
        except (ValueError, TypeError):
            payload = {"job_id": job_id, "assessment_id": str(assessment_id), "status": "failed", "error_category": "invalid_request"}
            _update_job(job_id, "security_assessment", "failed", resource_id=str(assessment_id), result=payload, error="Invalid assessment_id.")
            job_store.clear_active_job("security_assessment", str(assessment_id), job_id)
            return payload

        db = session_override if session_override is not None else get_session_factory()()
        existing = db.get(SecurityAssessment, a_uuid)
        if existing is None:
            payload = {"job_id": job_id, "assessment_id": assessment_id, "status": "failed", "error_category": "assessment_not_found"}
            _update_job(job_id, "security_assessment", "failed", resource_id=assessment_id, result=payload, error="Assessment not found.")
            job_store.clear_active_job("security_assessment", assessment_id, job_id)
            return payload

        if existing.status in ("completed", "failed", "cancelled"):
            payload = {"job_id": job_id, "assessment_id": assessment_id, "status": existing.status, "skipped_reason": "already_terminal"}
            _update_job(job_id, "security_assessment", existing.status, resource_id=assessment_id, result=payload)
            job_store.clear_active_job("security_assessment", assessment_id, job_id)
            return payload

        # Atomic queued -> running claim prevents duplicate concurrent execution
        claimed = SecurityAssessmentService.claim_for_execution(db, a_uuid)
        if claimed is None:
            return {"job_id": job_id, "assessment_id": assessment_id, "status": "running", "skipped_reason": "already_claimed"}

        _update_job(job_id, "security_assessment", "running", resource_id=assessment_id)

        # Revalidate authorization before any assessment execution
        try:
            auth = TargetAuthorizationService.validate_active_authorization(
                db,
                authorization_id=claimed.authorization_id,
                project_id=claimed.project_id,
                actor_id="celery:security_assessment",
            )
            slot_handle = TargetAuthorizationService.acquire_concurrency_slot(
                auth,
                worker_id=job_id,
                ttl_seconds=300,
                require_distributed_controls=require_distributed_controls,
                cache=cache,
            )
        except AppError as exc:
            SecurityAssessmentService.fail_assessment(
                db, a_uuid, failure_category=exc.code.lower(), failure_detail=exc.message
            )
            payload = {"job_id": job_id, "assessment_id": assessment_id, "status": "failed", "error_category": exc.code.lower()}
            _update_job(job_id, "security_assessment", "failed", resource_id=assessment_id, result=payload, error=exc.message)
            job_store.clear_active_job("security_assessment", assessment_id, job_id)
            return payload

        # Observe cross-process cancellation signal before completing lifecycle shell
        if cache.is_cancellation_requested(str(claimed.test_run_id)):
            db.refresh(claimed)
            final_status = "cancelled" if claimed.status == "cancelled" else "cancelled"
            payload = {"job_id": job_id, "assessment_id": assessment_id, "status": final_status, "error_category": "cancelled"}
            _update_job(job_id, "security_assessment", final_status, resource_id=assessment_id, result=payload)
            job_store.clear_active_job("security_assessment", assessment_id, job_id)
            return payload

        # Phase 5.3 lifecycle shell completes cleanly without executing vulnerability scanners
        SecurityAssessmentService.complete_assessment(db, a_uuid)
        payload = {
            "job_id": job_id,
            "assessment_id": assessment_id,
            "test_run_id": str(claimed.test_run_id),
            "status": "completed",
            "mode": "lifecycle_shell",
        }
        _update_job(job_id, "security_assessment", "completed", resource_id=assessment_id, result=payload)
        job_store.clear_active_job("security_assessment", assessment_id, job_id)
        return payload
    except Exception as exc:
        if db is not None:
            try:
                db.rollback()
                SecurityAssessmentService.fail_assessment(db, uuid.UUID(str(assessment_id)), failure_category="worker_exception", failure_detail=type(exc).__name__)
            except Exception:
                pass
        payload = {"job_id": job_id, "assessment_id": str(assessment_id), "status": "failed", "error_category": "worker_exception"}
        _update_job(job_id, "security_assessment", "failed", resource_id=str(assessment_id), result=payload, error="Security assessment failed.")
        job_store.clear_active_job("security_assessment", str(assessment_id), job_id)
        return payload
    finally:
        if slot_handle is not None:
            TargetAuthorizationService.release_concurrency_slot(slot_handle, cache=cache)
        if db is not None and owns_session:
            try:
                db.close()
            except Exception:
                pass
        correlation_id_ctx.reset(corr_token)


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
