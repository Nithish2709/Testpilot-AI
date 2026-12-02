"""Target Application registration and query endpoints."""

from typing import Literal, Optional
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
from app.repositories.domain import ApplicationRepository
from app.schemas.application import ApplicationCreate, ApplicationOut
from app.schemas.common import ApiResponse, PaginatedData, PaginationMeta
from app.services.platform_service import ApplicationService, get_owned_application_or_403

router = APIRouter(prefix="/applications", tags=["Applications"], dependencies=[Depends(enforce_rate_limit)])


@router.get(
    "",
    response_model=ApiResponse[PaginatedData[ApplicationOut]],
    summary="List registered target applications",
)
def list_applications(
    application_type: Optional[Literal["web", "api", "hybrid"]] = None,
    search: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    sort_by: Literal["created_at", "application_name", "application_type"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    owner_filter = None if current_user.role == "admin" else current_user.user_id
    items, meta = ApplicationRepository.list_applications(
        db,
        owner_id=owner_filter,
        application_type=application_type,
        search=search,
        page=page,
        page_size=page_size,
        sort_by=sort_by,
        sort_order=sort_order,
    )
    out = [ApplicationOut.model_validate(item) for item in items]
    return ApiResponse(
        message="Applications retrieved successfully",
        data=PaginatedData(items=out, pagination=PaginationMeta(**meta)),
    )


@router.post(
    "",
    response_model=ApiResponse[ApplicationOut],
    status_code=status.HTTP_201_CREATED,
    summary="Register an authorized target application",
)
def register_application(
    payload: ApplicationCreate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    idem_key: Optional[str] = Depends(get_idempotency_key),
):
    scope = f"{current_user.user_id}:POST:/applications"
    cached = check_idempotent_replay(scope, idem_key)
    if cached:
        return JSONResponse(status_code=cached["status_code"], content=cached["body"])

    app_obj = ApplicationService.register(db, payload, current_user)
    resp = ApiResponse(message="Application registered successfully", data=ApplicationOut.model_validate(app_obj))
    store_idempotent_result(scope, idem_key, status.HTTP_201_CREATED, resp.model_dump(mode="json"))
    return resp


@router.get(
    "/{application_id}",
    response_model=ApiResponse[ApplicationOut],
    summary="Retrieve a registered target application by ID",
)
def get_application(
    application_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    app_obj = get_owned_application_or_403(db, application_id, current_user)
    return ApiResponse(message="Application retrieved successfully", data=ApplicationOut.model_validate(app_obj))
