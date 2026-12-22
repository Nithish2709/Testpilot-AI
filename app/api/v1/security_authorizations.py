"""TargetAuthorization management endpoints for Phase 5.2 security safety core."""

from typing import Optional
import uuid
from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session
from app.api.deps import enforce_rate_limit, get_current_user, get_db_session
from app.models import User
from app.schemas.common import ApiResponse, PaginatedData, PaginationMeta
from app.schemas.security_authorization import (
    TargetAuthorizationCreate,
    TargetAuthorizationOut,
    TargetAuthorizationRevoke,
)
from app.services.target_authorization_service import TargetAuthorizationService

router = APIRouter(tags=["Security Authorizations"], dependencies=[Depends(enforce_rate_limit)])


@router.post(
    "/projects/{project_id}/security-authorizations",
    response_model=ApiResponse[TargetAuthorizationOut],
    status_code=status.HTTP_201_CREATED,
    summary="Create an explicit, scope-bound target authorization for security assessments",
)
def create_target_authorization(
    project_id: uuid.UUID,
    payload: TargetAuthorizationCreate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    auth = TargetAuthorizationService.create_authorization(
        db,
        project_id=project_id,
        payload=payload,
        current_user=current_user,
    )
    return ApiResponse(
        message="Target authorization created successfully",
        data=TargetAuthorizationOut.model_validate(auth),
    )


@router.get(
    "/projects/{project_id}/security-authorizations",
    response_model=ApiResponse[PaginatedData[TargetAuthorizationOut]],
    summary="List target authorizations for a project",
)
def list_target_authorizations(
    project_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    items, meta = TargetAuthorizationService.list_project_authorizations(
        db,
        project_id=project_id,
        current_user=current_user,
        page=page,
        page_size=page_size,
    )
    return ApiResponse(
        message="Target authorizations retrieved successfully",
        data=PaginatedData(
            items=[TargetAuthorizationOut.model_validate(i) for i in items],
            pagination=PaginationMeta(**meta),
        ),
    )


@router.get(
    "/security-authorizations/{authorization_id}",
    response_model=ApiResponse[TargetAuthorizationOut],
    summary="Retrieve a target authorization by ID (cross-project existence hidden)",
)
def get_target_authorization(
    authorization_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    auth = TargetAuthorizationService.get_authorization_or_403(db, authorization_id, current_user)
    return ApiResponse(
        message="Target authorization retrieved successfully",
        data=TargetAuthorizationOut.model_validate(auth),
    )


@router.post(
    "/security-authorizations/{authorization_id}/revoke",
    response_model=ApiResponse[TargetAuthorizationOut],
    summary="Revoke an active target authorization immediately",
)
def revoke_target_authorization(
    authorization_id: uuid.UUID,
    payload: Optional[TargetAuthorizationRevoke] = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    reason = payload.reason if payload is not None else None
    auth = TargetAuthorizationService.revoke_authorization(
        db,
        authorization_id=authorization_id,
        current_user=current_user,
        reason=reason,
    )
    return ApiResponse(
        message="Target authorization revoked successfully",
        data=TargetAuthorizationOut.model_validate(auth),
    )
