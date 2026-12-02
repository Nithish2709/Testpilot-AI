"""Non-blocking Celery/Redis async job dispatcher with JobStore tracking."""

from datetime import datetime, timezone
from typing import Any, Dict, Optional
import uuid
from app.core.cache import job_store
from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger("dispatcher")


def enqueue_async_job(
    job_type: str,
    celery_task: Any,
    resource_id: str,
    task_kwargs: Dict[str, Any],
    job_id: Optional[str] = None,
) -> str:
    """
    Register an asynchronous job in JobStore and dispatch to Celery when broker is active.

    Always returns immediately without blocking the FastAPI request thread.
    """
    settings = get_settings()
    assigned_job_id = job_id or str(uuid.uuid4())
    job_store.save_job(
        assigned_job_id,
        {
            "job_id": assigned_job_id,
            "job_type": job_type,
            "status": "queued",
            "resource_id": resource_id,
            "result": None,
            "error": None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    )

    if not settings.celery_task_always_eager:
        try:
            celery_task.apply_async(kwargs={"job_id": assigned_job_id, **task_kwargs})
        except Exception as exc:
            logger.warning("celery_dispatch_deferred", job_id=assigned_job_id, job_type=job_type, error=type(exc).__name__)
    return assigned_job_id
