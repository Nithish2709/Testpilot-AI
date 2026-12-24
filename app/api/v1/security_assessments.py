"""Authenticated SecurityAssessment lifecycle API endpoints (Phase 5.3)."""

from typing import Optional
import uuid
from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from app.api.deps import (
    check_idempotent_replay,
    enforce_rate_limit,
    get_current_user,
    get_db_session,
    get_idempotency_key,
    store_idempotent_result,
)
from app.models import User
from app.schemas.common import ApiResponse, JobAcceptedData, PaginatedData, PaginationMeta
from app.schemas.security_assessment import (
    SecurityAssessmentCreate,
    SecurityAssessmentOut,
    SecurityAssessmentStatusOut,
)
from app.services.security_assessment_service import SecurityAssessmentService
from app.workers.dispatcher import enqueue_async_job
from app.workers.tasks import execute_security_assessment_task

router = APIRouter(tags=["Security Assessments"], dependencies=[Depends(enforce_rate_limit)])


@router.post(
    "/projects/{project_id}/security-assessments",
    response_model=ApiResponse[dict],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Create and queue an authorized security assessment",
)
def create_security_assessment(
    project_id: uuid.UUID,
    payload: SecurityAssessmentCreate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    idem_key: Optional[str] = Depends(get_idempotency_key),
):
    scope = f"{current_user.user_id}:POST:/projects/{project_id}/security-assessments"
    cached = check_idempotent_replay(scope, idem_key)
    if cached:
        return JSONResponse(status_code=cached["status_code"], content=cached["body"])

    assessment = SecurityAssessmentService.create_assessment(
        db,
        project_id=project_id,
        payload=payload,
        current_user=current_user,
    )
    job_id = enqueue_async_job(
        job_type="security_assessment",
        celery_task=execute_security_assessment_task,
        resource_id=str(assessment.assessment_id),
        task_kwargs={"assessment_id": str(assessment.assessment_id)},
        prevent_duplicate_active=True,
        raise_on_dispatch_error=True,
    )
    out = {
        "assessment": SecurityAssessmentOut.model_validate(assessment).model_dump(mode="json"),
        "job": JobAcceptedData(
            job_id=job_id,
            status="queued",
            resource_id=str(assessment.assessment_id),
            resource_type="security_assessment",
            status_url=f"/api/v1/jobs/{job_id}",
        ).model_dump(mode="json"),
    }
    resp = ApiResponse(message="Security assessment queued successfully", data=out)
    store_idempotent_result(scope, idem_key, status.HTTP_202_ACCEPTED, resp.model_dump(mode="json"))
    return resp


@router.get(
    "/projects/{project_id}/security-assessments",
    response_model=ApiResponse[PaginatedData[SecurityAssessmentOut]],
    summary="List security assessments for a project",
)
def list_security_assessments(
    project_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    items, meta = SecurityAssessmentService.list_project_assessments(
        db,
        project_id=project_id,
        current_user=current_user,
        page=page,
        page_size=page_size,
    )
    return ApiResponse(
        message="Security assessments retrieved successfully",
        data=PaginatedData(
            items=[SecurityAssessmentOut.model_validate(i) for i in items],
            pagination=PaginationMeta(**meta),
        ),
    )


@router.get(
    "/security-assessments/{assessment_id}",
    response_model=ApiResponse[SecurityAssessmentOut],
    summary="Retrieve security assessment details (cross-project existence hidden)",
)
def get_security_assessment(
    assessment_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    assessment = SecurityAssessmentService.get_assessment_or_404(db, assessment_id, current_user)
    return ApiResponse(
        message="Security assessment retrieved successfully",
        data=SecurityAssessmentOut.model_validate(assessment),
    )


@router.get(
    "/security-assessments/{assessment_id}/status",
    response_model=ApiResponse[SecurityAssessmentStatusOut],
    summary="Retrieve security assessment lifecycle status",
)
def get_security_assessment_status(
    assessment_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    a = SecurityAssessmentService.get_assessment_or_404(db, assessment_id, current_user)
    return ApiResponse(
        message="Security assessment status retrieved successfully",
        data=SecurityAssessmentStatusOut(
            assessment_id=a.assessment_id,
            test_run_id=a.test_run_id,
            authorization_id=a.authorization_id,
            status=a.status,
            failure_category=a.failure_category,
            started_at=a.started_at,
            completed_at=a.completed_at,
            cancelled_at=a.cancelled_at,
        ),
    )


@router.post(
    "/security-assessments/{assessment_id}/cancel",
    response_model=ApiResponse[SecurityAssessmentOut],
    summary="Cancel a queued or running security assessment",
)
def cancel_security_assessment(
    assessment_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    assessment, _ = SecurityAssessmentService.cancel_assessment(
        db,
        assessment_id=assessment_id,
        current_user=current_user,
    )
    return ApiResponse(
        message="Security assessment cancelled successfully",
        data=SecurityAssessmentOut.model_validate(assessment),
    )
