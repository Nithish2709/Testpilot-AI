"""Domain repositories enforcing parameterized SQLAlchemy 2.x queries."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
import uuid
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from app.models import (
    AgentExecution,
    Application,
    Defect,
    Evidence,
    PerformanceMetric,
    Persona,
    PersonaWorkflow,
    Project,
    Report,
    Requirement,
    RequirementWorkflow,
    TestConfiguration,
    TestResult,
    TestRun,
    User,
    Workflow,
    WorkflowVersion,
)
from app.repositories.base import paginate_query


class UserRepository:
    @staticmethod
    def get_by_id(db: Session, user_id: uuid.UUID) -> Optional[User]:
        return db.get(User, user_id)

    @staticmethod
    def get_by_email(db: Session, email: str) -> Optional[User]:
        return db.execute(select(User).where(User.email == email.lower())).scalar_one_or_none()

    @staticmethod
    def create(db: Session, username: str, email: str, password_hash: str, role: str = "developer") -> User:
        user = User(username=username, email=email.lower(), password_hash=password_hash, role=role)
        db.add(user)
        db.flush()
        db.refresh(user)
        return user


class ApplicationRepository:
    @staticmethod
    def get_by_id(db: Session, application_id: uuid.UUID) -> Optional[Application]:
        return db.get(Application, application_id)

    @staticmethod
    def create(
        db: Session,
        owner_id: uuid.UUID,
        application_name: str,
        application_url: str,
        application_type: str,
    ) -> Application:
        app = Application(
            owner_id=owner_id,
            application_name=application_name,
            application_url=application_url,
            application_type=application_type,
        )
        db.add(app)
        db.flush()
        db.refresh(app)
        return app

    @staticmethod
    def list_applications(
        db: Session,
        owner_id: Optional[uuid.UUID] = None,
        application_type: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: Optional[str] = None,
        sort_order: str = "desc",
    ) -> Tuple[List[Application], Dict[str, int]]:
        stmt = select(Application)
        if owner_id is not None:
            stmt = stmt.where(Application.owner_id == owner_id)
        if application_type:
            stmt = stmt.where(Application.application_type == application_type)
        if search:
            stmt = stmt.where(Application.application_name.ilike(f"%{search}%"))

        return paginate_query(
            db,
            Application,
            stmt,
            sort_fields={
                "created_at": Application.created_at,
                "application_name": Application.application_name,
                "application_type": Application.application_type,
            },
            default_sort="created_at",
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )


class ProjectRepository:
    @staticmethod
    def get_by_id(db: Session, project_id: uuid.UUID) -> Optional[Project]:
        return db.get(Project, project_id)

    @staticmethod
    def create(
        db: Session,
        user_id: uuid.UUID,
        application_id: uuid.UUID,
        project_name: str,
        description: Optional[str] = None,
    ) -> Project:
        project = Project(
            user_id=user_id,
            application_id=application_id,
            project_name=project_name,
            description=description,
            status="active",
        )
        db.add(project)
        db.flush()
        db.refresh(project)
        return project

    @staticmethod
    def list_projects(
        db: Session,
        user_id: Optional[uuid.UUID] = None,
        status_filter: Optional[str] = None,
        application_id: Optional[uuid.UUID] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: Optional[str] = None,
        sort_order: str = "desc",
    ) -> Tuple[List[Project], Dict[str, int]]:
        stmt = select(Project)
        if user_id is not None:
            stmt = stmt.where(Project.user_id == user_id)
        if status_filter:
            stmt = stmt.where(Project.status == status_filter)
        if application_id is not None:
            stmt = stmt.where(Project.application_id == application_id)
        if search:
            stmt = stmt.where(Project.project_name.ilike(f"%{search}%"))

        return paginate_query(
            db,
            Project,
            stmt,
            sort_fields={
                "created_at": Project.created_at,
                "updated_at": Project.updated_at,
                "project_name": Project.project_name,
                "status": Project.status,
            },
            default_sort="created_at",
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )


class RequirementRepository:
    @staticmethod
    def create(
        db: Session,
        project_id: uuid.UUID,
        title: str,
        description: Optional[str],
        expected_behaviour: str,
        priority: str,
    ) -> Requirement:
        req = Requirement(
            project_id=project_id,
            title=title,
            description=description,
            expected_behaviour=expected_behaviour,
            priority=priority,
        )
        db.add(req)
        db.flush()
        db.refresh(req)
        return req

    @staticmethod
    def list_by_project(
        db: Session,
        project_id: uuid.UUID,
        priority: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: Optional[str] = None,
        sort_order: str = "desc",
    ) -> Tuple[List[Requirement], Dict[str, int]]:
        stmt = select(Requirement).where(Requirement.project_id == project_id)
        if priority:
            stmt = stmt.where(Requirement.priority == priority)
        return paginate_query(
            db,
            Requirement,
            stmt,
            sort_fields={"created_at": Requirement.created_at, "priority": Requirement.priority, "title": Requirement.title},
            default_sort="created_at",
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )


class PersonaRepository:
    @staticmethod
    def create(
        db: Session,
        project_id: uuid.UUID,
        persona_name: str,
        user_role: str,
        behaviour_description: Optional[str],
    ) -> Persona:
        persona = Persona(
            project_id=project_id,
            persona_name=persona_name,
            user_role=user_role,
            behaviour_description=behaviour_description,
        )
        db.add(persona)
        db.flush()
        db.refresh(persona)
        return persona

    @staticmethod
    def list_by_project(
        db: Session,
        project_id: uuid.UUID,
        user_role: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: Optional[str] = None,
        sort_order: str = "desc",
    ) -> Tuple[List[Persona], Dict[str, int]]:
        stmt = select(Persona).where(Persona.project_id == project_id)
        if user_role:
            stmt = stmt.where(Persona.user_role == user_role)
        return paginate_query(
            db,
            Persona,
            stmt,
            sort_fields={"created_at": Persona.created_at, "persona_name": Persona.persona_name},
            default_sort="created_at",
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )


class WorkflowRepository:
    @staticmethod
    def get_by_id(db: Session, workflow_id: uuid.UUID) -> Optional[Workflow]:
        return db.get(Workflow, workflow_id)

    @staticmethod
    def get_latest_version(db: Session, workflow_id: uuid.UUID) -> Optional[WorkflowVersion]:
        stmt = (
            select(WorkflowVersion)
            .where(WorkflowVersion.workflow_id == workflow_id)
            .order_by(WorkflowVersion.version_number.desc())
            .limit(1)
        )
        return db.execute(stmt).scalar_one_or_none()

    @staticmethod
    def create_with_version(
        db: Session,
        project_id: uuid.UUID,
        workflow_name: str,
        description: Optional[str],
        steps: List[Dict[str, Any]],
        changelog: Optional[str],
        status: str = "pending_review",
        requirement_ids: Optional[List[uuid.UUID]] = None,
        persona_ids: Optional[List[uuid.UUID]] = None,
    ) -> Tuple[Workflow, WorkflowVersion]:
        wf = Workflow(
            project_id=project_id,
            workflow_name=workflow_name,
            description=description,
            steps=steps,
        )
        db.add(wf)
        db.flush()

        ver = WorkflowVersion(
            workflow_id=wf.workflow_id,
            version_number=1,
            steps=steps,
            changelog=changelog,
            status=status,
        )
        db.add(ver)
        db.flush()

        for rid in requirement_ids or []:
            req = db.get(Requirement, rid)
            if req and req.project_id == project_id:
                db.add(RequirementWorkflow(project_id=project_id, requirement_id=rid, workflow_id=wf.workflow_id))

        for pid in persona_ids or []:
            persona = db.get(Persona, pid)
            if persona and persona.project_id == project_id:
                db.add(PersonaWorkflow(project_id=project_id, persona_id=pid, workflow_id=wf.workflow_id))

        db.flush()
        db.refresh(wf)
        db.refresh(ver)
        return wf, ver

    @staticmethod
    def list_by_project(
        db: Session,
        project_id: uuid.UUID,
        page: int = 1,
        page_size: int = 20,
        sort_by: Optional[str] = None,
        sort_order: str = "desc",
    ) -> Tuple[List[Workflow], Dict[str, int]]:
        stmt = select(Workflow).where(Workflow.project_id == project_id)
        return paginate_query(
            db,
            Workflow,
            stmt,
            sort_fields={"created_at": Workflow.created_at, "workflow_name": Workflow.workflow_name},
            default_sort="created_at",
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )


class TestConfigurationRepository:
    @staticmethod
    def get_by_id(db: Session, config_id: uuid.UUID) -> Optional[TestConfiguration]:
        return db.get(TestConfiguration, config_id)

    @staticmethod
    def create(
        db: Session,
        project_id: uuid.UUID,
        config_name: str,
        virtual_users: int,
        duration_seconds: int,
        test_type: str,
        ramp_up_seconds: int,
    ) -> TestConfiguration:
        cfg = TestConfiguration(
            project_id=project_id,
            config_name=config_name,
            virtual_users=virtual_users,
            duration_seconds=duration_seconds,
            test_type=test_type,
            ramp_up_seconds=ramp_up_seconds,
        )
        db.add(cfg)
        db.flush()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def list_by_project(
        db: Session,
        project_id: uuid.UUID,
        test_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: Optional[str] = None,
        sort_order: str = "desc",
    ) -> Tuple[List[TestConfiguration], Dict[str, int]]:
        stmt = select(TestConfiguration).where(TestConfiguration.project_id == project_id)
        if test_type:
            stmt = stmt.where(TestConfiguration.test_type == test_type)
        return paginate_query(
            db,
            TestConfiguration,
            stmt,
            sort_fields={"created_at": TestConfiguration.created_at, "config_name": TestConfiguration.config_name},
            default_sort="created_at",
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )


class TestRunRepository:
    @staticmethod
    def get_by_id(db: Session, test_run_id: uuid.UUID) -> Optional[TestRun]:
        return db.get(TestRun, test_run_id)

    @staticmethod
    def create(
        db: Session,
        project_id: uuid.UUID,
        config: TestConfiguration,
    ) -> TestRun:
        snapshot = {
            "config_id": str(config.config_id),
            "config_name": config.config_name,
            "virtual_users": config.virtual_users,
            "duration_seconds": config.duration_seconds,
            "test_type": config.test_type,
            "ramp_up_seconds": config.ramp_up_seconds,
            "frozen_at": datetime.now(timezone.utc).isoformat(),
        }
        run = TestRun(
            project_id=project_id,
            config_id=config.config_id,
            configuration_snapshot=snapshot,
            status="queued",
        )
        db.add(run)
        db.flush()
        db.refresh(run)
        return run

    @staticmethod
    def list_runs(
        db: Session,
        owner_id: Optional[uuid.UUID] = None,
        project_id: Optional[uuid.UUID] = None,
        status_filter: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: Optional[str] = None,
        sort_order: str = "desc",
    ) -> Tuple[List[TestRun], Dict[str, int]]:
        stmt = select(TestRun).join(Project, Project.project_id == TestRun.project_id)
        if owner_id is not None:
            stmt = stmt.where(Project.user_id == owner_id)
        if project_id is not None:
            stmt = stmt.where(TestRun.project_id == project_id)
        if status_filter:
            stmt = stmt.where(TestRun.status == status_filter)
        return paginate_query(
            db,
            TestRun,
            stmt,
            sort_fields={"created_at": TestRun.created_at, "status": TestRun.status},
            default_sort="created_at",
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )

    @staticmethod
    def get_run_artifacts(db: Session, test_run_id: uuid.UUID) -> Tuple[List[TestResult], List[Defect], List[PerformanceMetric]]:
        results = list(
            db.execute(select(TestResult).where(TestResult.test_run_id == test_run_id).order_by(TestResult.executed_at.asc()))
            .scalars()
            .all()
        )
        defects = list(
            db.execute(select(Defect).where(Defect.test_run_id == test_run_id).order_by(Defect.created_at.desc()))
            .scalars()
            .all()
        )
        metrics = list(
            db.execute(select(PerformanceMetric).where(PerformanceMetric.test_run_id == test_run_id).order_by(PerformanceMetric.recorded_at.asc()))
            .scalars()
            .all()
        )
        return results, defects, metrics


class EvidenceRepository:
    """Repository managing SQLAlchemy persistence and lookup for Evidence metadata records."""

    @staticmethod
    def get_by_id(db: Session, evidence_id: uuid.UUID) -> Optional[Evidence]:
        return db.get(Evidence, evidence_id)

    @staticmethod
    def get_by_run_and_storage_path(
        db: Session,
        test_run_id: uuid.UUID,
        storage_path: str,
    ) -> Optional[Evidence]:
        stmt = select(Evidence).where(
            Evidence.test_run_id == test_run_id,
            Evidence.storage_path == storage_path,
        )
        return db.execute(stmt).scalar_one_or_none()

    @staticmethod
    def create(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        evidence_type: str,
        storage_path: str,
        evidence_id: Optional[uuid.UUID] = None,
        result_id: Optional[uuid.UUID] = None,
        defect_id: Optional[uuid.UUID] = None,
        content_type: Optional[str] = None,
        step_id: Optional[str] = None,
        file_size_bytes: Optional[int] = None,
        captured_at: Optional[datetime] = None,
        evidence_metadata: Optional[Dict[str, Any]] = None,
    ) -> Evidence:
        rec = Evidence(
            evidence_id=evidence_id or uuid.uuid4(),
            test_run_id=test_run_id,
            result_id=result_id,
            defect_id=defect_id,
            evidence_type=evidence_type,
            storage_path=storage_path,
            content_type=content_type,
            step_id=step_id,
            file_size_bytes=file_size_bytes,
            captured_at=captured_at,
            evidence_metadata=evidence_metadata,
        )
        db.add(rec)
        db.flush()
        db.refresh(rec)
        return rec

    @staticmethod
    def list_all_by_run(db: Session, test_run_id: uuid.UUID) -> List[Evidence]:
        stmt = (
            select(Evidence)
            .where(Evidence.test_run_id == test_run_id)
            .order_by(Evidence.captured_at.asc(), Evidence.created_at.asc())
        )
        return list(db.execute(stmt).scalars().all())

    @staticmethod
    def list_by_run(
        db: Session,
        test_run_id: uuid.UUID,
        evidence_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: Optional[str] = None,
        sort_order: str = "asc",
    ) -> Tuple[List[Evidence], Dict[str, int]]:
        stmt = select(Evidence).where(Evidence.test_run_id == test_run_id)
        if evidence_type:
            stmt = stmt.where(Evidence.evidence_type == evidence_type)
        return paginate_query(
            db,
            Evidence,
            stmt,
            sort_fields={
                "created_at": Evidence.created_at,
                "captured_at": Evidence.captured_at,
                "evidence_type": Evidence.evidence_type,
            },
            default_sort="created_at",
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )

    @staticmethod
    def list_all_by_result(db: Session, result_id: uuid.UUID) -> List[Evidence]:
        stmt = (
            select(Evidence)
            .where(Evidence.result_id == result_id)
            .order_by(Evidence.captured_at.asc(), Evidence.created_at.asc())
        )
        return list(db.execute(stmt).scalars().all())

    @staticmethod
    def list_by_result(
        db: Session,
        result_id: uuid.UUID,
        evidence_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: Optional[str] = None,
        sort_order: str = "asc",
    ) -> Tuple[List[Evidence], Dict[str, int]]:
        stmt = select(Evidence).where(Evidence.result_id == result_id)
        if evidence_type:
            stmt = stmt.where(Evidence.evidence_type == evidence_type)
        return paginate_query(
            db,
            Evidence,
            stmt,
            sort_fields={
                "created_at": Evidence.created_at,
                "captured_at": Evidence.captured_at,
                "evidence_type": Evidence.evidence_type,
            },
            default_sort="created_at",
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )

    @staticmethod
    def delete_by_id(db: Session, evidence_id: uuid.UUID) -> bool:
        rec = db.get(Evidence, evidence_id)
        if rec is None:
            return False
        db.delete(rec)
        db.flush()
        return True

    @staticmethod
    def list_expired_eligible(
        db: Session,
        *,
        cutoff_at: datetime,
        limit: int = 100,
    ) -> List[Evidence]:
        """Return bounded expired Evidence rows whose parent TestRun is not queued or running."""
        effective_ts = func.coalesce(Evidence.captured_at, Evidence.created_at)
        stmt = (
            select(Evidence)
            .join(TestRun, TestRun.test_run_id == Evidence.test_run_id)
            .where(TestRun.status.notin_(("queued", "running")))
            .where(effective_ts <= cutoff_at)
            .order_by(effective_ts.asc(), Evidence.evidence_id.asc())
            .limit(max(1, int(limit)))
        )
        return list(db.execute(stmt).scalars().all())

    @staticmethod
    def list_batch(db: Session, *, limit: int = 500, offset: int = 0) -> List[Evidence]:
        stmt = (
            select(Evidence)
            .order_by(Evidence.created_at.asc(), Evidence.evidence_id.asc())
            .offset(max(0, int(offset)))
            .limit(max(1, int(limit)))
        )
        return list(db.execute(stmt).scalars().all())

    @staticmethod
    def list_active_run_ids(db: Session) -> Set[uuid.UUID]:
        stmt = select(TestRun.test_run_id).where(TestRun.status.in_(("queued", "running")))
        return set(db.execute(stmt).scalars().all())

    @staticmethod
    def get_run_statuses(db: Session, run_ids: Sequence[uuid.UUID]) -> Dict[uuid.UUID, str]:
        if not run_ids:
            return {}
        stmt = select(TestRun.test_run_id, TestRun.status).where(TestRun.test_run_id.in_(list(run_ids)))
        return {row[0]: row[1] for row in db.execute(stmt).all()}


class TestResultRepository:
    """Repository managing SQLAlchemy persistence and lookup for TestResult records."""

    @staticmethod
    def get_by_id(db: Session, result_id: uuid.UUID) -> Optional[TestResult]:
        return db.get(TestResult, result_id)

    @staticmethod
    def create(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        test_name: str,
        status: str,
        result_id: Optional[uuid.UUID] = None,
        task_id: Optional[uuid.UUID] = None,
        execution_id: Optional[uuid.UUID] = None,
        error_message: Optional[str] = None,
        expected_value: Optional[Any] = None,
        actual_value: Optional[Any] = None,
        executed_at: Optional[datetime] = None,
    ) -> TestResult:
        rec = TestResult(
            result_id=result_id or uuid.uuid4(),
            test_run_id=test_run_id,
            task_id=task_id,
            execution_id=execution_id,
            test_name=test_name[:150],
            status=status,
            error_message=error_message,
            expected_value=expected_value,
            actual_value=actual_value,
            executed_at=executed_at or datetime.now(timezone.utc),
        )
        db.add(rec)
        db.flush()
        db.refresh(rec)
        return rec

    @staticmethod
    def list_by_run(db: Session, test_run_id: uuid.UUID) -> List[TestResult]:
        stmt = (
            select(TestResult)
            .where(TestResult.test_run_id == test_run_id)
            .order_by(TestResult.executed_at.asc(), TestResult.result_id.asc())
        )
        return list(db.execute(stmt).scalars().all())


class PerformanceMetricRepository:
    """Repository managing SQLAlchemy persistence and lookup for PerformanceMetric records."""

    @staticmethod
    def get_by_id(db: Session, metric_id: uuid.UUID) -> Optional[PerformanceMetric]:
        return db.get(PerformanceMetric, metric_id)

    @staticmethod
    def create(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        metric_name: str,
        metric_value: float,
        unit: str,
        metric_id: Optional[uuid.UUID] = None,
        labels: Optional[Dict[str, Any]] = None,
        recorded_at: Optional[datetime] = None,
    ) -> PerformanceMetric:
        rec = PerformanceMetric(
            metric_id=metric_id or uuid.uuid4(),
            test_run_id=test_run_id,
            metric_name=metric_name[:100],
            metric_value=float(metric_value),
            unit=unit[:30],
            labels=labels,
            recorded_at=recorded_at or datetime.now(timezone.utc),
        )
        db.add(rec)
        db.flush()
        db.refresh(rec)
        return rec

    @staticmethod
    def list_by_run(db: Session, test_run_id: uuid.UUID) -> List[PerformanceMetric]:
        stmt = (
            select(PerformanceMetric)
            .where(PerformanceMetric.test_run_id == test_run_id)
            .order_by(PerformanceMetric.recorded_at.asc(), PerformanceMetric.metric_id.asc())
        )
        return list(db.execute(stmt).scalars().all())


class ReportRepository:
    @staticmethod
    def get_by_id(db: Session, report_id: uuid.UUID) -> Optional[Report]:
        return db.get(Report, report_id)

    @staticmethod
    def get_by_run_and_storage_path(
        db: Session,
        test_run_id: uuid.UUID,
        storage_path: str,
    ) -> Optional[Report]:
        stmt = select(Report).where(
            Report.test_run_id == test_run_id,
            Report.storage_path == storage_path,
        )
        return db.execute(stmt).scalar_one_or_none()

    @staticmethod
    def create(
        db: Session,
        test_run_id: uuid.UUID,
        report_type: str,
        storage_path: str,
        *,
        intelligence_snapshot: Optional[Dict[str, Any]] = None,
        intelligence_schema_version: Optional[str] = None,
        intelligence_generated_at: Optional[datetime] = None,
    ) -> Report:
        rep = Report(
            test_run_id=test_run_id,
            report_type=report_type,
            storage_path=storage_path,
            intelligence_snapshot=intelligence_snapshot,
            intelligence_schema_version=intelligence_schema_version,
            intelligence_generated_at=intelligence_generated_at,
        )
        db.add(rep)
        db.flush()
        db.refresh(rep)
        return rep

    @staticmethod
    def save_intelligence_snapshot(
        db: Session,
        report: Report,
        *,
        intelligence_snapshot: Dict[str, Any],
        intelligence_schema_version: str,
        intelligence_generated_at: datetime,
    ) -> Report:
        report.intelligence_snapshot = intelligence_snapshot
        report.intelligence_schema_version = intelligence_schema_version
        report.intelligence_generated_at = intelligence_generated_at
        db.flush()
        db.refresh(report)
        return report

    @staticmethod
    def list_by_run(
        db: Session,
        test_run_id: uuid.UUID,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[Report], Dict[str, int]]:
        stmt = select(Report).where(Report.test_run_id == test_run_id)
        return paginate_query(
            db,
            Report,
            stmt,
            sort_fields={"generated_at": Report.generated_at},
            default_sort="generated_at",
            page=page,
            page_size=page_size,
            sort_by="generated_at",
            sort_order="desc",
        )


class AgentExecutionRepository:
    @staticmethod
    def create(
        db: Session,
        project_id: uuid.UUID,
        agent_name: str,
        input_data: Dict[str, Any],
        test_run_id: Optional[uuid.UUID] = None,
        status: str = "queued",
    ) -> AgentExecution:
        rec = AgentExecution(
            project_id=project_id,
            test_run_id=test_run_id,
            agent_name=agent_name,
            status=status,
            input_data=input_data,
        )
        db.add(rec)
        db.flush()
        db.refresh(rec)
        return rec
