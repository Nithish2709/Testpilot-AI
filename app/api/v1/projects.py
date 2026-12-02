"""Project management endpoints (1 Project -> Exactly 1 TargetApplication)."""

from typing import Literal, Optional
import uuid
from fastapi import APIRouter, Depends, Query, Response, status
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
from app.repositories.domain import ProjectRepository
from app.schemas.common import ApiResponse, PaginatedData, PaginationMeta
from app.schemas.project import ProjectCreate, ProjectOut, ProjectUpdate
from app.services.platform_service import ProjectService, get_owned_project_or_403

router = APIRouter(prefix="/projects", tags=["Projects"], dependencies=[Depends(enforce_rate_limit)])


@router.get(
    "",
    response_model=ApiResponse[PaginatedData[ProjectOut]],
    summary="List projects with pagination, filtering, and sorting",
)
def list_projects(
    status_filter: Optional[Literal["active", "archived", "disabled"]] = Query(default=None, alias="status"),
    application_id: Optional[uuid.UUID] = None,
    search: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    sort_by: Literal["created_at", "updated_at", "project_name", "status"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    user_filter = None if current_user.role == "admin" else current_user.user_id
    items, meta = ProjectRepository.list_projects(
        db,
        user_id=user_filter,
        status_filter=status_filter,
        application_id=application_id,
        search=search,
        page=page,
        page_size=page_size,
        sort_by=sort_by,
        sort_order=sort_order,
    )
    out = [ProjectOut.model_validate(item) for item in items]
    return ApiResponse(
        message="Projects retrieved successfully",
        data=PaginatedData(items=out, pagination=PaginationMeta(**meta)),
    )


@router.post(
    "",
    response_model=ApiResponse[ProjectOut],
    status_code=status.HTTP_201_CREATED,
    summary="Create a new project targeting a registered TargetApplication",
)
def create_project(
    payload: ProjectCreate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    idem_key: Optional[str] = Depends(get_idempotency_key),
):
    scope = f"{current_user.user_id}:POST:/projects"
    cached = check_idempotent_replay(scope, idem_key)
    if cached:
        return JSONResponse(status_code=cached["status_code"], content=cached["body"])

    project = ProjectService.create(db, payload, current_user)
    resp = ApiResponse(message="Project created successfully", data=ProjectOut.model_validate(project))
    store_idempotent_result(scope, idem_key, status.HTTP_201_CREATED, resp.model_dump(mode="json"))
    return resp


@router.get(
    "/{project_id}",
    response_model=ApiResponse[ProjectOut],
    summary="Retrieve a project by ID",
)
def get_project(
    project_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    project = get_owned_project_or_403(db, project_id, current_user)
    return ApiResponse(message="Project retrieved successfully", data=ProjectOut.model_validate(project))


@router.patch(
    "/{project_id}",
    response_model=ApiResponse[ProjectOut],
    summary="Update a project's metadata or lifecycle status",
)
def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    project = ProjectService.update(db, project_id, payload, current_user)
    return ApiResponse(message="Project updated successfully", data=ProjectOut.model_validate(project))


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Archive/disable a project",
)
def delete_project(
    project_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    ProjectService.delete(db, project_id, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
