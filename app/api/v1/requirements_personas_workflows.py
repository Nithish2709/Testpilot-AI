"""Requirements, Personas, Workflows, and Test Configuration endpoints."""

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
from app.repositories.domain import (
    PersonaRepository,
    RequirementRepository,
    TestConfigurationRepository,
    WorkflowRepository,
)
from app.schemas.common import ApiResponse, JobAcceptedData, PaginatedData, PaginationMeta
from app.schemas.execution_reports import (
    TestConfigurationCreate,
    TestConfigurationOut,
    WorkflowCreate,
    WorkflowOut,
    WorkflowReviewRequest,
    WorkflowVersionOut,
)
from app.schemas.requirements_personas import PersonaCreate, PersonaOut, RequirementAnalyzeRequest, RequirementOut
from app.services.platform_service import (
    PersonaService,
    RequirementService,
    TestConfigurationService,
    WorkflowService,
    get_owned_project_or_403,
)

router = APIRouter(tags=["Requirements, Personas, Workflows & Configs"], dependencies=[Depends(enforce_rate_limit)])


# --- Requirements ---

@router.post(
    "/projects/{project_id}/requirements/analyze",
    response_model=ApiResponse[JobAcceptedData],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Submit requirement descriptions for asynchronous AI analysis",
)
def analyze_requirements(
    project_id: uuid.UUID,
    payload: RequirementAnalyzeRequest,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    idem_key: Optional[str] = Depends(get_idempotency_key),
):
    scope = f"{current_user.user_id}:POST:/projects/{project_id}/requirements/analyze"
    cached = check_idempotent_replay(scope, idem_key)
    if cached:
        return JSONResponse(status_code=cached["status_code"], content=cached["body"])

    job_id, exec_id = RequirementService.enqueue_analysis(db, project_id, payload, current_user)
    data = JobAcceptedData(
        job_id=job_id,
        status="queued",
        resource_id=exec_id,
        resource_type="agent_execution",
        status_url=f"/api/v1/jobs/{job_id}",
    )
    resp = ApiResponse(message="Requirement analysis job accepted", data=data)
    store_idempotent_result(scope, idem_key, status.HTTP_202_ACCEPTED, resp.model_dump(mode="json"))
    return resp


@router.get(
    "/projects/{project_id}/requirements",
    response_model=ApiResponse[PaginatedData[RequirementOut]],
    summary="List project requirements",
)
def list_requirements(
    project_id: uuid.UUID,
    priority: Optional[Literal["low", "medium", "high", "critical"]] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    sort_by: Literal["created_at", "priority", "title"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    get_owned_project_or_403(db, project_id, current_user)
    items, meta = RequirementRepository.list_by_project(db, project_id, priority, page, page_size, sort_by, sort_order)
    return ApiResponse(
        message="Requirements retrieved successfully",
        data=PaginatedData(items=[RequirementOut.model_validate(i) for i in items], pagination=PaginationMeta(**meta)),
    )


# --- Personas ---

@router.post(
    "/projects/{project_id}/personas",
    response_model=ApiResponse[PersonaOut],
    status_code=status.HTTP_201_CREATED,
    summary="Create a simulated user persona for a project",
)
def create_persona(
    project_id: uuid.UUID,
    payload: PersonaCreate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    persona = PersonaService.create(db, project_id, payload, current_user)
    return ApiResponse(message="Persona created successfully", data=PersonaOut.model_validate(persona))


@router.get(
    "/projects/{project_id}/personas",
    response_model=ApiResponse[PaginatedData[PersonaOut]],
    summary="List simulated personas for a project",
)
def list_personas(
    project_id: uuid.UUID,
    user_role: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    sort_by: Literal["created_at", "persona_name"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    get_owned_project_or_403(db, project_id, current_user)
    items, meta = PersonaRepository.list_by_project(db, project_id, user_role, page, page_size, sort_by, sort_order)
    return ApiResponse(
        message="Personas retrieved successfully",
        data=PaginatedData(items=[PersonaOut.model_validate(i) for i in items], pagination=PaginationMeta(**meta)),
    )


# --- Workflows ---

@router.post(
    "/projects/{project_id}/workflows",
    response_model=ApiResponse[WorkflowOut],
    status_code=status.HTTP_201_CREATED,
    summary="Create a versioned workflow (requires review/approval if AI-generated)",
)
def create_workflow(
    project_id: uuid.UUID,
    payload: WorkflowCreate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    wf, ver = WorkflowService.create(db, project_id, payload, current_user)
    out = WorkflowOut.model_validate(wf)
    out.latest_version = WorkflowVersionOut.model_validate(ver)
    return ApiResponse(message="Workflow created successfully", data=out)


@router.get(
    "/projects/{project_id}/workflows",
    response_model=ApiResponse[PaginatedData[WorkflowOut]],
    summary="List workflows for a project",
)
def list_workflows(
    project_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    sort_by: Literal["created_at", "workflow_name"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    get_owned_project_or_403(db, project_id, current_user)
    items, meta = WorkflowRepository.list_by_project(db, project_id, page, page_size, sort_by, sort_order)
    outs = []
    for wf in items:
        ver = WorkflowRepository.get_latest_version(db, wf.workflow_id)
        out = WorkflowOut.model_validate(wf)
        if ver:
            out.latest_version = WorkflowVersionOut.model_validate(ver)
        outs.append(out)
    return ApiResponse(
        message="Workflows retrieved successfully",
        data=PaginatedData(items=outs, pagination=PaginationMeta(**meta)),
    )


@router.get(
    "/workflows/{workflow_id}",
    response_model=ApiResponse[WorkflowOut],
    summary="Get a workflow and its latest version metadata",
)
def get_workflow(
    workflow_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    wf = WorkflowService.get_workflow_or_403(db, workflow_id, current_user)
    ver = WorkflowRepository.get_latest_version(db, wf.workflow_id)
    out = WorkflowOut.model_validate(wf)
    if ver:
        out.latest_version = WorkflowVersionOut.model_validate(ver)
    return ApiResponse(message="Workflow retrieved successfully", data=out)


@router.post(
    "/workflows/{workflow_id}/approve",
    response_model=ApiResponse[WorkflowOut],
    summary="Approve a generated workflow version for test execution",
)
def approve_workflow(
    workflow_id: uuid.UUID,
    payload: Optional[WorkflowReviewRequest] = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    wf, ver = WorkflowService.review_workflow(
        db,
        workflow_id,
        "approved",
        current_user,
        review_notes=payload.review_notes if payload else None,
    )
    out = WorkflowOut.model_validate(wf)
    out.latest_version = WorkflowVersionOut.model_validate(ver)
    return ApiResponse(message="Workflow approved successfully", data=out)


@router.post(
    "/workflows/{workflow_id}/reject",
    response_model=ApiResponse[WorkflowOut],
    summary="Reject a generated workflow version",
)
def reject_workflow(
    workflow_id: uuid.UUID,
    payload: Optional[WorkflowReviewRequest] = None,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    wf, ver = WorkflowService.review_workflow(
        db,
        workflow_id,
        "rejected",
        current_user,
        review_notes=payload.review_notes if payload else None,
    )
    out = WorkflowOut.model_validate(wf)
    out.latest_version = WorkflowVersionOut.model_validate(ver)
    return ApiResponse(message="Workflow rejected", data=out)


# --- Test Configurations ---

@router.post(
    "/projects/{project_id}/test-configurations",
    response_model=ApiResponse[TestConfigurationOut],
    status_code=status.HTTP_201_CREATED,
    summary="Create a reusable test configuration template",
)
def create_test_configuration(
    project_id: uuid.UUID,
    payload: TestConfigurationCreate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    cfg = TestConfigurationService.create(db, project_id, payload, current_user)
    return ApiResponse(message="Test configuration created successfully", data=TestConfigurationOut.model_validate(cfg))


@router.get(
    "/projects/{project_id}/test-configurations",
    response_model=ApiResponse[PaginatedData[TestConfigurationOut]],
    summary="List project test configuration templates",
)
def list_test_configurations(
    project_id: uuid.UUID,
    test_type: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    sort_by: Literal["created_at", "config_name"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    get_owned_project_or_403(db, project_id, current_user)
    items, meta = TestConfigurationRepository.list_by_project(db, project_id, test_type, page, page_size, sort_by, sort_order)
    return ApiResponse(
        message="Test configurations retrieved successfully",
        data=PaginatedData(
            items=[TestConfigurationOut.model_validate(i) for i in items],
            pagination=PaginationMeta(**meta),
        ),
    )
