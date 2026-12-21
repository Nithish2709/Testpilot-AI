"""Test Runs, Results, and Reports endpoints."""

from io import BytesIO
from typing import List, Literal, Optional
import uuid
from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session
from app.api.deps import (
    check_idempotent_replay,
    enforce_rate_limit,
    get_current_user,
    get_db_session,
    get_execution_orchestration_service,
    get_idempotency_key,
    get_report_export_store,
    store_idempotent_result,
)
from app.models import User
from app.repositories.domain import ReportRepository, TestRunRepository
from app.schemas.common import ApiResponse, JobAcceptedData, PaginatedData, PaginationMeta
from app.schemas.execution_reports import (
    DefectOut,
    PerformanceMetricOut,
    ReportCreateRequest,
    ReportExportDeleteOut,
    ReportExportOut,
    ReportIntelligenceOut,
    ReportOut,
    TestResultOut,
    TestRunCreate,
    TestRunOut,
    TestRunResultsOut,
)
from app.services.platform_service import ReportService, TestRunService
from app.services.report_export_service import LocalReportExportStore, ReportExportService
from app.services.report_intelligence_service import ReportIntelligenceService
from app.workers.dispatcher import enqueue_async_job
from app.workers.tasks import export_report_task

router = APIRouter(tags=["Test Runs & Reports"], dependencies=[Depends(enforce_rate_limit)])


@router.post(
    "/test-runs",
    response_model=ApiResponse[dict],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Schedule a new asynchronous test run (freezes configuration snapshot)",
)
def start_test_run(
    payload: TestRunCreate,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    idem_key: Optional[str] = Depends(get_idempotency_key),
):
    scope = f"{current_user.user_id}:POST:/test-runs"
    cached = check_idempotent_replay(scope, idem_key)
    if cached:
        return JSONResponse(status_code=cached["status_code"], content=cached["body"])

    run, job_id = TestRunService.start_run(db, payload.project_id, payload.config_id, current_user)
    out = {
        "test_run": TestRunOut.model_validate(run).model_dump(mode="json"),
        "job": JobAcceptedData(
            job_id=job_id,
            status="queued",
            resource_id=str(run.test_run_id),
            resource_type="test_run",
            status_url=f"/api/v1/jobs/{job_id}",
        ).model_dump(mode="json"),
    }
    resp = ApiResponse(message="Test run queued successfully", data=out)
    store_idempotent_result(scope, idem_key, status.HTTP_202_ACCEPTED, resp.model_dump(mode="json"))
    return resp


@router.get(
    "/test-runs",
    response_model=ApiResponse[PaginatedData[TestRunOut]],
    summary="List test runs with pagination and status filtering",
)
def list_test_runs(
    project_id: Optional[uuid.UUID] = None,
    status_filter: Optional[Literal["queued", "running", "completed", "failed", "cancelled"]] = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    sort_by: Literal["created_at", "status"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    owner_filter = None if current_user.role == "admin" else current_user.user_id
    items, meta = TestRunRepository.list_runs(db, owner_filter, project_id, status_filter, page, page_size, sort_by, sort_order)
    return ApiResponse(
        message="Test runs retrieved successfully",
        data=PaginatedData(items=[TestRunOut.model_validate(i) for i in items], pagination=PaginationMeta(**meta)),
    )


@router.get(
    "/test-runs/{test_run_id}",
    response_model=ApiResponse[TestRunOut],
    summary="Get a test run and its immutable configuration snapshot",
)
def get_test_run(
    test_run_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    run = TestRunService.get_run_or_403(db, test_run_id, current_user)
    return ApiResponse(message="Test run retrieved successfully", data=TestRunOut.model_validate(run))


@router.post(
    "/test-runs/{test_run_id}/cancel",
    response_model=ApiResponse[TestRunOut],
    summary="Cancel a queued or running test run",
)
def cancel_test_run(
    test_run_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    orchestration_service=Depends(get_execution_orchestration_service),
):
    run = TestRunService.cancel_run(
        db,
        test_run_id,
        current_user,
        orchestration_service=orchestration_service,
    )
    return ApiResponse(message="Test run cancelled successfully", data=TestRunOut.model_validate(run))


@router.get(
    "/test-runs/{test_run_id}/results",
    response_model=ApiResponse[TestRunResultsOut],
    summary="Retrieve execution results, defects, and performance metrics for a test run",
)
def get_test_run_results(
    test_run_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    run = TestRunService.get_run_or_403(db, test_run_id, current_user)
    results, defects, metrics = TestRunRepository.get_run_artifacts(db, test_run_id)
    data = TestRunResultsOut(
        test_run=TestRunOut.model_validate(run),
        results=[TestResultOut.model_validate(r) for r in results],
        defects=[DefectOut.model_validate(d) for d in defects],
        metrics=[PerformanceMetricOut.model_validate(m) for m in metrics],
    )
    return ApiResponse(message="Test run results retrieved successfully", data=data)


@router.post(
    "/test-runs/{test_run_id}/reports",
    response_model=ApiResponse[JobAcceptedData],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request asynchronous report generation for a test run",
)
def create_report(
    test_run_id: uuid.UUID,
    payload: ReportCreateRequest,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    idem_key: Optional[str] = Depends(get_idempotency_key),
):
    scope = f"{current_user.user_id}:POST:/test-runs/{test_run_id}/reports"
    cached = check_idempotent_replay(scope, idem_key)
    if cached:
        return JSONResponse(status_code=cached["status_code"], content=cached["body"])

    job_id = ReportService.enqueue_generation(
        db,
        test_run_id,
        payload.report_type,
        current_user,
        baseline_run_id=payload.baseline_run_id,
        bottleneck_thresholds=payload.bottleneck_thresholds.model_dump() if payload.bottleneck_thresholds else None,
        regression_thresholds=payload.regression_thresholds.model_dump() if payload.regression_thresholds else None,
    )
    data = JobAcceptedData(
        job_id=job_id,
        status="queued",
        resource_id=str(test_run_id),
        resource_type="report_generation",
        status_url=f"/api/v1/jobs/{job_id}",
    )
    resp = ApiResponse(message="Report generation job accepted", data=data)
    store_idempotent_result(scope, idem_key, status.HTTP_202_ACCEPTED, resp.model_dump(mode="json"))
    return resp


@router.get(
    "/test-runs/{test_run_id}/reports",
    response_model=ApiResponse[PaginatedData[ReportOut]],
    summary="List reports generated for a test run",
)
def list_run_reports(
    test_run_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    TestRunService.get_run_or_403(db, test_run_id, current_user)
    items, meta = ReportRepository.list_by_run(db, test_run_id, page, page_size)
    return ApiResponse(
        message="Reports retrieved successfully",
        data=PaginatedData(items=[ReportOut.model_validate(r) for r in items], pagination=PaginationMeta(**meta)),
    )


@router.get(
    "/reports/{report_id}",
    response_model=ApiResponse[ReportOut],
    summary="Get report metadata by report ID",
)
def get_report(
    report_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    rep = ReportService.get_report_or_403(db, report_id, current_user)
    return ApiResponse(message="Report retrieved successfully", data=ReportOut.model_validate(rep))


@router.get(
    "/reports/{report_id}/intelligence",
    response_model=ApiResponse[ReportIntelligenceOut],
    summary="Retrieve persisted execution intelligence snapshot for a report",
)
def get_report_intelligence(
    report_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    rep = ReportService.get_report_or_403(db, report_id, current_user)
    intelligence = ReportIntelligenceService.load_persisted_snapshot(rep)
    return ApiResponse(message="Report intelligence snapshot retrieved successfully", data=intelligence)


# ---------------------------------------------------------------------------
# Phase 4.13: Report Document Export Endpoints (PDF / HTML)
# ---------------------------------------------------------------------------

def _enqueue_report_export(
    *,
    report_id: uuid.UUID,
    export_format: Literal["pdf", "html"],
    db: Session,
    current_user: User,
    idem_key: Optional[str],
):
    scope = f"{current_user.user_id}:POST:/reports/{report_id}/exports/{export_format}"
    cached = check_idempotent_replay(scope, idem_key)
    if cached:
        return JSONResponse(status_code=cached["status_code"], content=cached["body"])

    exp, created_new = ReportExportService.request_export(db, report_id, export_format, current_user)
    job_id = str(exp.export_id)
    if created_new:
        job_id = enqueue_async_job(
            job_type="report_export",
            celery_task=export_report_task,
            resource_id=str(exp.export_id),
            task_kwargs={
                "export_id": str(exp.export_id),
                "report_id": str(report_id),
                "export_format": export_format,
            },
        )
    data = {
        "export": ReportExportOut.model_validate(exp).model_dump(mode="json"),
        "job": JobAcceptedData(
            job_id=job_id,
            status=exp.status,
            resource_id=str(exp.export_id),
            resource_type="report_export",
            status_url=f"/api/v1/jobs/{job_id}",
        ).model_dump(mode="json"),
    }
    resp = ApiResponse(
        message="Report export job accepted" if created_new else "Existing report export reused",
        data=data,
    )
    store_idempotent_result(scope, idem_key, status.HTTP_202_ACCEPTED, resp.model_dump(mode="json"))
    return resp


@router.post(
    "/reports/{report_id}/exports/pdf",
    response_model=ApiResponse[dict],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request asynchronous PDF export for a report",
)
def export_report_pdf(
    report_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    idem_key: Optional[str] = Depends(get_idempotency_key),
):
    return _enqueue_report_export(
        report_id=report_id,
        export_format="pdf",
        db=db,
        current_user=current_user,
        idem_key=idem_key,
    )


@router.post(
    "/reports/{report_id}/exports/html",
    response_model=ApiResponse[dict],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Request asynchronous standalone HTML export for a report",
)
def export_report_html(
    report_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    idem_key: Optional[str] = Depends(get_idempotency_key),
):
    return _enqueue_report_export(
        report_id=report_id,
        export_format="html",
        db=db,
        current_user=current_user,
        idem_key=idem_key,
    )


@router.get(
    "/reports/{report_id}/exports",
    response_model=ApiResponse[List[ReportExportOut]],
    summary="List exported PDF/HTML documents for a report",
)
def list_report_exports(
    report_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    items = ReportExportService.list_by_report_or_403(db, report_id, current_user)
    return ApiResponse(
        message="Report exports retrieved successfully",
        data=[ReportExportOut.model_validate(i) for i in items],
    )


@router.get(
    "/reports/{report_id}/exports/{export_id}/download",
    summary="Download a completed private PDF/HTML report export",
)
def download_report_export(
    report_id: uuid.UUID,
    export_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    export_store: LocalReportExportStore = Depends(get_report_export_store),
):
    exp = ReportExportService.get_export_for_download(db, report_id, export_id, current_user)
    content = export_store.read_export(exp.storage_path)
    ext = ".pdf" if exp.export_format == "pdf" else ".html"
    filename = f"report_{report_id.hex[:8]}_{export_id.hex[:8]}{ext}"
    media_type = exp.mime_type or ("application/pdf" if exp.export_format == "pdf" else "text/html; charset=utf-8")
    return StreamingResponse(
        BytesIO(content),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete(
    "/reports/{report_id}/exports/{export_id}",
    response_model=ApiResponse[ReportExportDeleteOut],
    summary="Safely delete a non-active PDF/HTML report export",
)
def delete_report_export(
    report_id: uuid.UUID,
    export_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    export_store: LocalReportExportStore = Depends(get_report_export_store),
):
    result = ReportExportService.delete_export(
        db,
        report_id=report_id,
        export_id=export_id,
        current_user=current_user,
        export_store=export_store,
    )
    return ApiResponse(
        message="Report export deleted successfully",
        data=ReportExportDeleteOut(**result),
    )
