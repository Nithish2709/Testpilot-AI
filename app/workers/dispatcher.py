"""Non-blocking Celery/Redis async job dispatcher with JobStore tracking."""

from datetime import datetime, timezone
from typing import Any, Dict, Optional
import uuid
from app.core.cache import job_store
from app.core.config import get_settings
from app.core.exceptions import ConflictError, ServiceUnavailableError
from app.core.logging import correlation_id_ctx, get_logger

logger = get_logger("dispatcher")


def enqueue_async_job(
    job_type: str,
    celery_task: Any,
    resource_id: str,
    task_kwargs: Dict[str, Any],
    job_id: Optional[str] = None,
    *,
    correlation_id: Optional[str] = None,
    prevent_duplicate_active: bool = False,
    raise_on_dispatch_error: bool = False,
) -> str:
    """
    Register an asynchronous job in JobStore and dispatch to Celery when broker is active.

    Always returns immediately without blocking the FastAPI request thread. Marks jobs as
    'failed' instead of leaving them permanently 'queued' when broker submission fails.
    """
    settings = get_settings()
    assigned_job_id = job_id or str(uuid.uuid4())
    eff_corr_id = correlation_id or correlation_id_ctx.get("-")
    if eff_corr_id == "-":
        eff_corr_id = assigned_job_id

    if prevent_duplicate_active:
        claimed = job_store.claim_active_job(job_type, resource_id, assigned_job_id)
        if not claimed:
            existing_job_id = job_store.get_active_job(job_type, resource_id)
            existing = job_store.get_job(existing_job_id) if existing_job_id else None
            if existing and existing.get("status") in {"queued", "running"}:
                raise ConflictError(
                    code="DUPLICATE_DISPATCH",
                    message=f"An active '{job_type}' job is already queued or running for this resource.",
                )
            # Clear stale terminal pointer and retry atomic claim once
            if existing_job_id:
                job_store.clear_active_job(job_type, resource_id, existing_job_id)
            if not job_store.claim_active_job(job_type, resource_id, assigned_job_id):
                raise ConflictError(
                    code="DUPLICATE_DISPATCH",
                    message=f"An active '{job_type}' job is already queued or running for this resource.",
                )

    now_iso = datetime.now(timezone.utc).isoformat()
    job_store.save_job(
        assigned_job_id,
        {
            "job_id": assigned_job_id,
            "job_type": job_type,
            "status": "queued",
            "resource_id": resource_id,
            "correlation_id": eff_corr_id,
            "result": None,
            "error": None,
            "updated_at": now_iso,
        },
    )
    if not prevent_duplicate_active:
        job_store.set_active_job(job_type, resource_id, assigned_job_id)

    if not settings.celery_task_always_eager:
        dispatch_kwargs = {"job_id": assigned_job_id, **task_kwargs}
        if "correlation_id" not in dispatch_kwargs and job_type == "test_run":
            dispatch_kwargs["correlation_id"] = eff_corr_id
        try:
            celery_task.apply_async(
                kwargs=dispatch_kwargs,
                headers={"correlation_id": eff_corr_id},
            )
        except Exception as exc:
            err_msg = "Celery broker unavailable; background task could not be submitted."
            job_store.save_job(
                assigned_job_id,
                {
                    "job_id": assigned_job_id,
                    "job_type": job_type,
                    "status": "failed",
                    "resource_id": resource_id,
                    "correlation_id": eff_corr_id,
                    "result": {
                        "job_id": assigned_job_id,
                        "resource_id": resource_id,
                        "correlation_id": eff_corr_id,
                        "status": "failed",
                        "error_category": "broker_unavailable",
                        "error_message": err_msg,
                    },
                    "error": err_msg,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            job_store.clear_active_job(job_type, resource_id, assigned_job_id)
            logger.error(
                "celery_dispatch_failed",
                job_id=assigned_job_id,
                job_type=job_type,
                resource_id=resource_id,
                correlation_id=eff_corr_id,
                error=type(exc).__name__,
            )
            if raise_on_dispatch_error:
                raise ServiceUnavailableError(
                    code="BROKER_UNAVAILABLE",
                    message=err_msg,
                ) from exc
    return assigned_job_id
