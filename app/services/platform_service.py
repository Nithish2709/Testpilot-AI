"""Business services for Applications, Projects, Workflows, TestConfigurations, TestRuns, and Reports."""

from datetime import datetime, timezone
from typing import Optional, Tuple
import uuid
from sqlalchemy.orm import Session
from app.core.cache import job_store
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.core.logging import correlation_id_ctx
from app.core.middleware import log_audit_event
from app.core.security import validate_target_url
from app.models import Application, Project, Report, TestConfiguration, TestRun, User, Workflow
from app.repositories.domain import (
    AgentExecutionRepository,
    ApplicationRepository,
    PersonaRepository,
    ProjectRepository,
    ReportRepository,
    RequirementRepository,
    TestConfigurationRepository,
    TestRunRepository,
    WorkflowRepository,
)
from app.schemas.application import ApplicationCreate
from app.schemas.execution_reports import TestConfigurationCreate, WorkflowCreate
from app.schemas.project import ProjectCreate, ProjectUpdate
from app.schemas.requirements_personas import PersonaCreate, RequirementAnalyzeRequest
from app.workers.dispatcher import enqueue_async_job
from app.workers.tasks import analyze_requirements_task, execute_test_run_task, generate_report_task


def _is_admin(user: User) -> bool:
    return user.role == "admin"


def _effective_role(user: User) -> str:
    return "developer" if user.role == "user" else user.role


def ensure_writer(user: User) -> None:
    if _effective_role(user) == "viewer":
        raise AuthorizationError(code="INSUFFICIENT_PERMISSIONS", message="Viewer accounts have read-only access.")


def get_owned_project_or_403(db: Session, project_id: uuid.UUID, current_user: User) -> Project:
    project = ProjectRepository.get_by_id(db, project_id)
    if not project:
        raise NotFoundError(code="PROJECT_NOT_FOUND", message="The requested project does not exist.")
    if not _is_admin(current_user) and project.user_id != current_user.user_id:
        raise AuthorizationError(code="FORBIDDEN_PROJECT_ACCESS", message="You do not own this project.")
    return project


def get_owned_application_or_403(db: Session, application_id: uuid.UUID, current_user: User) -> Application:
    app = ApplicationRepository.get_by_id(db, application_id)
    if not app:
        raise NotFoundError(code="APPLICATION_NOT_FOUND", message="The requested application does not exist.")
    if not _is_admin(current_user) and app.owner_id != current_user.user_id:
        raise AuthorizationError(code="FORBIDDEN_APPLICATION_ACCESS", message="You do not have access to this application.")
    return app


class ApplicationService:
    @staticmethod
    def register(db: Session, payload: ApplicationCreate, current_user: User) -> Application:
        ensure_writer(current_user)
        safe_url = validate_target_url(payload.application_url)
        app = ApplicationRepository.create(
            db,
            owner_id=current_user.user_id,
            application_name=payload.application_name,
            application_url=safe_url,
            application_type=payload.application_type,
        )
        db.commit()
        log_audit_event("APPLICATION_REGISTER", actor_id=str(current_user.user_id), resource_type="application", resource_id=str(app.application_id))
        return app


class ProjectService:
    @staticmethod
    def create(db: Session, payload: ProjectCreate, current_user: User) -> Project:
        ensure_writer(current_user)
        app = get_owned_application_or_403(db, payload.application_id, current_user)
        project = ProjectRepository.create(
            db,
            user_id=current_user.user_id,
            application_id=app.application_id,
            project_name=payload.project_name,
            description=payload.description,
        )
        db.commit()
        log_audit_event("PROJECT_CREATE", actor_id=str(current_user.user_id), resource_type="project", resource_id=str(project.project_id))
        return project

    @staticmethod
    def update(db: Session, project_id: uuid.UUID, payload: ProjectUpdate, current_user: User) -> Project:
        ensure_writer(current_user)
        project = get_owned_project_or_403(db, project_id, current_user)
        if payload.project_name is not None:
            project.project_name = payload.project_name
        if payload.description is not None:
            project.description = payload.description
        if payload.status is not None:
            project.status = payload.status
        db.commit()
        db.refresh(project)
        return project

    @staticmethod
    def delete(db: Session, project_id: uuid.UUID, current_user: User) -> None:
        ensure_writer(current_user)
        project = get_owned_project_or_403(db, project_id, current_user)
        project.status = "disabled"
        db.commit()
        log_audit_event("PROJECT_ARCHIVE", actor_id=str(current_user.user_id), resource_type="project", resource_id=str(project_id))


class RequirementService:
    @staticmethod
    def enqueue_analysis(
        db: Session,
        project_id: uuid.UUID,
        payload: RequirementAnalyzeRequest,
        current_user: User,
    ) -> Tuple[str, str]:
        ensure_writer(current_user)
        project = get_owned_project_or_403(db, project_id, current_user)
        app = ApplicationRepository.get_by_id(db, project.application_id) if project.application_id else None
        app_url = app.application_url if app else "https://authorized-target.invalid"

        agent_exec = AgentExecutionRepository.create(
            db,
            project_id=project.project_id,
            agent_name="Requirement Analyzer",
            input_data={
                "feature_descriptions": payload.feature_descriptions,
                "expected_behaviour": payload.expected_behaviour,
                "default_priority": payload.default_priority,
            },
            status="queued",
        )
        db.commit()

        job_id = enqueue_async_job(
            job_type="requirement_analysis",
            celery_task=analyze_requirements_task,
            resource_id=str(project.project_id),
            task_kwargs={
                "agent_execution_id": str(agent_exec.agent_execution_id),
                "project_id": str(project.project_id),
                "application_url": app_url,
                "feature_descriptions": payload.feature_descriptions,
                "expected_behaviour": payload.expected_behaviour,
                "default_priority": payload.default_priority,
            },
        )
        return job_id, str(agent_exec.agent_execution_id)


class PersonaService:
    @staticmethod
    def create(db: Session, project_id: uuid.UUID, payload: PersonaCreate, current_user: User):
        ensure_writer(current_user)
        get_owned_project_or_403(db, project_id, current_user)
        persona = PersonaRepository.create(
            db,
            project_id=project_id,
            persona_name=payload.persona_name,
            user_role=payload.user_role,
            behaviour_description=payload.behaviour_description,
        )
        db.commit()
        return persona


class WorkflowService:
    @staticmethod
    def create(db: Session, project_id: uuid.UUID, payload: WorkflowCreate, current_user: User):
        ensure_writer(current_user)
        get_owned_project_or_403(db, project_id, current_user)
        initial_status = "pending_review" if payload.is_ai_generated else "approved"
        wf, ver = WorkflowRepository.create_with_version(
            db,
            project_id=project_id,
            workflow_name=payload.workflow_name,
            description=payload.description,
            steps=payload.steps,
            changelog=payload.changelog,
            status=initial_status,
            requirement_ids=payload.requirement_ids,
            persona_ids=payload.persona_ids,
        )
        db.commit()
        return wf, ver

    @staticmethod
    def get_workflow_or_403(db: Session, workflow_id: uuid.UUID, current_user: User) -> Workflow:
        wf = WorkflowRepository.get_by_id(db, workflow_id)
        if not wf:
            raise NotFoundError(code="WORKFLOW_NOT_FOUND", message="The requested workflow does not exist.")
        get_owned_project_or_403(db, wf.project_id, current_user)
        return wf

    @staticmethod
    def review_workflow(
        db: Session,
        workflow_id: uuid.UUID,
        target_status: str,
        current_user: User,
        review_notes: Optional[str] = None,
    ):
        ensure_writer(current_user)
        wf = WorkflowService.get_workflow_or_403(db, workflow_id, current_user)
        ver = WorkflowRepository.get_latest_version(db, wf.workflow_id)
        if not ver:
            raise NotFoundError(code="WORKFLOW_VERSION_NOT_FOUND", message="No version exists for this workflow.")
        ver.status = target_status
        if review_notes:
            ver.changelog = f"{ver.changelog or ''} | Review ({target_status}): {review_notes}".strip(" |")
        db.commit()
        db.refresh(ver)
        log_audit_event(
            f"WORKFLOW_{target_status.upper()}",
            actor_id=str(current_user.user_id),
            resource_type="workflow",
            resource_id=str(workflow_id),
        )
        return wf, ver


class TestConfigurationService:
    @staticmethod
    def create(db: Session, project_id: uuid.UUID, payload: TestConfigurationCreate, current_user: User) -> TestConfiguration:
        ensure_writer(current_user)
        get_owned_project_or_403(db, project_id, current_user)
        cfg = TestConfigurationRepository.create(
            db,
            project_id=project_id,
            config_name=payload.config_name,
            virtual_users=payload.virtual_users,
            duration_seconds=payload.duration_seconds,
            test_type=payload.test_type,
            ramp_up_seconds=payload.ramp_up_seconds,
        )
        db.commit()
        return cfg


class TestRunService:
    @staticmethod
    def get_run_or_403(db: Session, test_run_id: uuid.UUID, current_user: User) -> TestRun:
        run = TestRunRepository.get_by_id(db, test_run_id)
        if not run:
            raise NotFoundError(code="TEST_RUN_NOT_FOUND", message="The requested test run does not exist.")
        get_owned_project_or_403(db, run.project_id, current_user)
        return run

    @staticmethod
    def start_run(db: Session, project_id: uuid.UUID, config_id: uuid.UUID, current_user: User) -> Tuple[TestRun, str]:
        ensure_writer(current_user)
        project = get_owned_project_or_403(db, project_id, current_user)
        cfg = TestConfigurationRepository.get_by_id(db, config_id)
        if not cfg:
            raise NotFoundError(code="CONFIG_NOT_FOUND", message="The specified test configuration does not exist.")
        if cfg.project_id != project.project_id:
            raise ValidationDomainError(
                code="CROSS_PROJECT_CONFIG",
                message="Test configuration must belong to the same project as the test run.",
            )

        run = TestRunRepository.create(db, project_id=project.project_id, config=cfg)
        db.commit()

        corr_id = correlation_id_ctx.get("-")
        try:
            job_id = enqueue_async_job(
                job_type="test_run",
                celery_task=execute_test_run_task,
                resource_id=str(run.test_run_id),
                task_kwargs={"test_run_id": str(run.test_run_id)},
                correlation_id=corr_id if corr_id != "-" else None,
                prevent_duplicate_active=True,
                raise_on_dispatch_error=True,
            )
        except ServiceUnavailableError:
            run.status = "failed"
            run.completed_at = datetime.now(timezone.utc)
            db.commit()
            raise

        log_audit_event("TEST_RUN_START", actor_id=str(current_user.user_id), resource_type="test_run", resource_id=str(run.test_run_id))
        return run, job_id

    @staticmethod
    def cancel_run(
        db: Session,
        test_run_id: uuid.UUID,
        current_user: User,
        *,
        orchestration_service: Optional[object] = None,
    ) -> TestRun:
        ensure_writer(current_user)
        run = TestRunService.get_run_or_403(db, test_run_id, current_user)
        if run.status in ("completed", "failed"):
            raise ConflictError(
                code="INVALID_RUN_STATE",
                message=f"Cannot cancel a test run that is already in state '{run.status}'.",
            )

        if orchestration_service is not None:
            orchestration_service.cancel_test_run(db, test_run_id=test_run_id, current_user=current_user)
            db.refresh(run)
        elif run.status != "cancelled":
            run.status = "cancelled"
            if run.started_at is not None and run.completed_at is None:
                run.completed_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(run)
            log_audit_event("TEST_RUN_CANCEL", actor_id=str(current_user.user_id), resource_type="test_run", resource_id=str(run.test_run_id))

        # Keep JobStore synchronized with cancelled TestRun state
        active_job_id = job_store.get_active_job("test_run", str(run.test_run_id))
        if active_job_id:
            existing_job = job_store.get_job(active_job_id) or {}
            job_store.save_job(
                active_job_id,
                {
                    **existing_job,
                    "job_id": active_job_id,
                    "job_type": "test_run",
                    "status": "cancelled",
                    "resource_id": str(run.test_run_id),
                    "result": {
                        **(existing_job.get("result") or {}),
                        "job_id": active_job_id,
                        "test_run_id": str(run.test_run_id),
                        "status": "cancelled",
                        "run_status": "cancelled",
                        "error_category": "cancelled",
                    },
                    "error": None,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
            job_store.clear_active_job("test_run", str(run.test_run_id), active_job_id)
        return run


class ReportService:
    @staticmethod
    def enqueue_generation(
        db: Session,
        test_run_id: uuid.UUID,
        report_type: str,
        current_user: User,
        *,
        baseline_run_id: Optional[uuid.UUID] = None,
        bottleneck_thresholds: Optional[dict] = None,
        regression_thresholds: Optional[dict] = None,
    ) -> str:
        ensure_writer(current_user)
        run = TestRunService.get_run_or_403(db, test_run_id, current_user)
        if baseline_run_id is not None:
            baseline_run = TestRunService.get_run_or_403(db, baseline_run_id, current_user)
            if baseline_run.project_id != run.project_id:
                raise ValidationDomainError(
                    code="CROSS_PROJECT_COMPARISON",
                    message="Baseline test run must belong to the same project.",
                )
        task_kwargs = {
            "test_run_id": str(run.test_run_id),
            "report_type": report_type,
        }
        if baseline_run_id is not None:
            task_kwargs["baseline_run_id"] = str(baseline_run_id)
        if bottleneck_thresholds is not None:
            task_kwargs["bottleneck_thresholds"] = bottleneck_thresholds
        if regression_thresholds is not None:
            task_kwargs["regression_thresholds"] = regression_thresholds
        job_id = enqueue_async_job(
            job_type="report_generation",
            celery_task=generate_report_task,
            resource_id=str(run.test_run_id),
            task_kwargs=task_kwargs,
        )
        return job_id

    @staticmethod
    def get_report_or_403(db: Session, report_id: uuid.UUID, current_user: User) -> Report:
        rep = ReportRepository.get_by_id(db, report_id)
        if not rep:
            raise NotFoundError(code="REPORT_NOT_FOUND", message="The requested report does not exist.")
        TestRunService.get_run_or_403(db, rep.test_run_id, current_user)
        return rep
