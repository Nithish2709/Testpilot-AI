"""Async job tracking, public liveness health, and admin AI provider health endpoints."""

from fastapi import APIRouter, Depends
from app.ai.gateway.router import get_ai_gateway
from app.api.deps import enforce_rate_limit, get_current_user, require_roles
from app.core.cache import job_store
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.models import User
from app.schemas.common import ApiResponse, JobStatusOut

router = APIRouter(tags=["Jobs & System Health"], dependencies=[Depends(enforce_rate_limit)])


@router.get(
    "/jobs/{job_id}",
    response_model=ApiResponse[JobStatusOut],
    summary="Query the status and output of an asynchronous Celery/AI job",
)
def get_job_status(job_id: str, _: User = Depends(get_current_user)):
    record = job_store.get_job(job_id)
    if not record:
        raise NotFoundError(code="JOB_NOT_FOUND", message="The requested background job was not found.")
    return ApiResponse(message="Job status retrieved", data=JobStatusOut(**record))


@router.get(
    "/health",
    response_model=ApiResponse[dict],
    summary="Public API liveness check (exposes no secrets or internal state)",
)
def health_check():
    settings = get_settings()
    return ApiResponse(
        message="TestPilot AI API is operational",
        data={"status": "healthy", "version": settings.app_version},
    )


@router.get(
    "/admin/ai/health",
    response_model=ApiResponse[dict],
    summary="Admin-only AI Gateway provider health & telemetry (never exposes API keys or prompts)",
)
async def ai_gateway_health(_: User = Depends(require_roles("admin"))):
    gateway = get_ai_gateway()
    settings = get_settings()
    providers = await gateway.get_health_telemetry()
    return ApiResponse(
        message="AI Gateway health telemetry retrieved",
        data={
            "primary_provider": settings.ai_primary_provider,
            "provider_order": settings.ai_provider_order_list,
            "fallback_enabled": settings.ai_fallback_enabled,
            "providers": [p.model_dump() for p in providers],
        },
    )
