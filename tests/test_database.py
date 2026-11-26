"""Automated Database Integrity and Validation Tests for TestPilot AI (Stage 5)."""

import os
import sys
import uuid
import sqlite3
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

# Add project root to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.db.base import Base
from app.models import (
    User,
    Project,
    Application,
    Requirement,
    Persona,
    Workflow,
    RequirementWorkflow,
    PersonaWorkflow,
    TestConfiguration,
    TestRun,
    SimulationTask,
    TestResult,
    PerformanceMetric,
    Defect,
    Evidence,
    AgentExecution,
    Report,
)

# Prevent Pytest from treating ORM models as test classes
TestConfiguration.__test__ = False
TestRun.__test__ = False
TestResult.__test__ = False


@pytest.fixture(scope="session")
def engine():
    """Create in-memory SQLite engine using StaticPool for shared in-memory state."""
    eng = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False
    )

    @event.listens_for(eng, "connect")
    def register_sqlite_functions(dbapi_conn, connection_record):
        if isinstance(dbapi_conn, sqlite3.Connection):
            dbapi_conn.create_function("gen_random_uuid", 0, lambda: str(uuid.uuid4()))
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)


@pytest.fixture(scope="function")
def db_session(engine):
    """Provide a clean transactional database session for each test function."""
    with Session(bind=engine, expire_on_commit=False) as session:
        yield session
        session.rollback()


# ---------------------------------------------------------
# Test Cases DB-01 to DB-20
# ---------------------------------------------------------

def test_db_01_create_user(db_session):
    """DB-01: Create a user with a unique email and verified role."""
    user = User(
        username="lead_tester",
        email=f"tester_{uuid.uuid4().hex[:6]}@testpilot.ai",
        password_hash="pbkdf2_sha256$hashed_secret",
        role="admin"
    )
    db_session.add(user)
    db_session.commit()

    assert user.user_id is not None
    assert user.role == "admin"
    assert user.username == "lead_tester"


def test_db_02_create_project_with_multiple_apps(db_session):
    """DB-02 & DB-03: Create project and register multiple applications under one project."""
    user = User(
        username="dev_owner",
        email=f"owner_{uuid.uuid4().hex[:6]}@testpilot.ai",
        password_hash="hash"
    )
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="E-Commerce Testing Suite", status="active")
    db_session.add(project)
    db_session.commit()

    app1 = Application(
        project_id=project.project_id,
        application_name="Web Storefront",
        application_url="https://storefront.test.local",
        application_type="web"
    )
    app2 = Application(
        project_id=project.project_id,
        application_name="Payments API Gateway",
        application_url="https://api.test.local",
        application_type="api"
    )
    db_session.add_all([app1, app2])
    db_session.commit()

    assert app1.application_id is not None
    assert app2.application_id is not None
    assert app1.project_id == project.project_id
    assert app2.project_id == project.project_id


def test_db_03_create_requirement_and_workflow_junction(db_session):
    """DB-04: Requirement ↔ Workflow Many-to-Many junction mapping."""
    user = User(username="analyst", email=f"analyst_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Banking Platform")
    db_session.add(project)
    db_session.commit()

    req = Requirement(
        project_id=project.project_id,
        title="Double-Transfer Guard",
        expected_behaviour="Simultaneous debit requests on balance boundary must yield exactly one success.",
        priority="critical"
    )
    wf = Workflow(
        project_id=project.project_id,
        workflow_name="Simultaneous Balance Transfer",
        steps=[{"step": 1, "action": "POST", "url": "/transfer", "payload": {"amount": 100}}]
    )
    db_session.add_all([req, wf])
    db_session.commit()

    # Link through RequirementWorkflow junction
    rw = RequirementWorkflow(
        project_id=project.project_id,
        requirement_id=req.requirement_id,
        workflow_id=wf.workflow_id
    )
    db_session.add(rw)
    db_session.commit()

    assert rw.requirement_id == req.requirement_id
    assert rw.workflow_id == wf.workflow_id
    assert rw.project_id == project.project_id


def test_db_04_persona_and_workflow_assignment(db_session):
    """DB-05: Persona ↔ Workflow Many-to-Many junction mapping."""
    user = User(username="persona_lead", email=f"personas_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Gig Economy Platform")
    db_session.add(project)
    db_session.commit()

    persona = Persona(
        project_id=project.project_id,
        persona_name="Fast Impatient Client",
        user_role="client",
        behaviour_description="Immediately hires without reviewing proposals"
    )
    wf = Workflow(
        project_id=project.project_id,
        workflow_name="One-Click Freelancer Hire",
        steps=[{"step": 1, "action": "POST", "path": "/hire", "freelancer_id": 42}]
    )
    db_session.add_all([persona, wf])
    db_session.commit()

    pw = PersonaWorkflow(
        project_id=project.project_id,
        persona_id=persona.persona_id,
        workflow_id=wf.workflow_id
    )
    db_session.add(pw)
    db_session.commit()

    assert pw.persona_id == persona.persona_id
    assert pw.workflow_id == wf.workflow_id


def test_db_05_test_configuration_and_immutable_test_run(db_session):
    """DB-06: TestConfiguration templates and immutable snapshot in TestRun."""
    user = User(username="load_runner", email=f"load_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Stress Testing Project")
    db_session.add(project)
    db_session.commit()

    config = TestConfiguration(
        project_id=project.project_id,
        config_name="50-VU Concurrency Spike",
        virtual_users=50,
        duration_seconds=300,
        test_type="spike",
        ramp_up_seconds=10
    )
    db_session.add(config)
    db_session.commit()

    # Immutable snapshot frozen at run time
    snapshot = {
        "virtual_users": config.virtual_users,
        "duration_seconds": config.duration_seconds,
        "test_type": config.test_type,
        "ramp_up_seconds": config.ramp_up_seconds
    }
    test_run = TestRun(
        project_id=project.project_id,
        config_id=config.config_id,
        configuration_snapshot=snapshot,
        status="running"
    )
    db_session.add(test_run)
    db_session.commit()

    assert test_run.test_run_id is not None
    assert test_run.configuration_snapshot["virtual_users"] == 50
    assert test_run.configuration_snapshot["test_type"] == "spike"


def test_db_06_simulation_task_with_workflow_snapshot(db_session):
    """DB-07: SimulationTask creation with immutable workflow snapshot."""
    user = User(username="worker_tester", email=f"worker_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Task Execution Suite")
    db_session.add(project)
    db_session.commit()

    config = TestConfiguration(
        project_id=project.project_id, config_name="Default Load", virtual_users=10, duration_seconds=60, test_type="load"
    )
    db_session.add(config)
    db_session.commit()

    test_run = TestRun(
        project_id=project.project_id,
        config_id=config.config_id,
        configuration_snapshot={"virtual_users": 10},
        status="running"
    )
    persona = Persona(project_id=project.project_id, persona_name="Alice", user_role="shopper")
    wf = Workflow(project_id=project.project_id, workflow_name="Checkout Flow", steps=[{"step": 1}])
    db_session.add_all([test_run, persona, wf])
    db_session.commit()

    task = SimulationTask(
        test_run_id=test_run.test_run_id,
        persona_id=persona.persona_id,
        workflow_id=wf.workflow_id,
        workflow_snapshot={"steps": [{"step": 1, "assert": "status == 200"}]},
        virtual_user_number=1,
        execution_engine="locust",
        status="running"
    )
    db_session.add(task)
    db_session.commit()

    assert task.task_id is not None
    assert task.workflow_snapshot["steps"][0]["assert"] == "status == 200"
    assert task.execution_engine == "locust"


def test_db_07_test_result_defect_and_evidence_linking(db_session):
    """DB-08: TestResult, Defect, and Evidence cross-referencing."""
    user = User(username="qa_lead", email=f"qa_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Defect Tracking Suite")
    db_session.add(project)
    db_session.commit()

    config = TestConfiguration(
        project_id=project.project_id, config_name="Basic", virtual_users=10, duration_seconds=60, test_type="load"
    )
    db_session.add(config)
    db_session.commit()

    test_run = TestRun(
        project_id=project.project_id, config_id=config.config_id, configuration_snapshot={}, status="completed"
    )
    db_session.add(test_run)
    db_session.commit()

    # Result
    res = TestResult(
        test_run_id=test_run.test_run_id,
        test_name="Concurrency Double-Debit Invariant",
        status="failed",
        error_message="Double deduction detected on simultaneous transfer",
        expected_value={"balance": 0},
        actual_value={"balance": -100}
    )
    db_session.add(res)
    db_session.commit()

    # Defect linked to result
    defect = Defect(
        test_run_id=test_run.test_run_id,
        result_id=res.result_id,
        title="Double-spend race condition on simultaneous balance debit",
        description="Two concurrent transfers debited the account below zero simultaneously.",
        severity="critical",
        status="open"
    )
    db_session.add(defect)
    db_session.commit()

    # Evidence linked to test_run, result, and defect
    evidence = Evidence(
        test_run_id=test_run.test_run_id,
        result_id=res.result_id,
        defect_id=defect.defect_id,
        evidence_type="screenshot",
        storage_path="/artifacts/evidence/race_screen_001.png",
        content_type="image/png"
    )
    db_session.add(evidence)
    db_session.commit()

    assert evidence.evidence_id is not None
    assert evidence.defect_id == defect.defect_id
    assert evidence.result_id == res.result_id
    assert defect.severity == "critical"


def test_db_08_performance_metric_agent_log_and_report(db_session):
    """DB-09: Performance metrics, AI agent execution, and report persistence."""
    user = User(username="reporter", email=f"report_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Report Generator Project")
    db_session.add(project)
    db_session.commit()

    config = TestConfiguration(
        project_id=project.project_id, config_name="Metrics Config", virtual_users=20, duration_seconds=120, test_type="load"
    )
    db_session.add(config)
    db_session.commit()

    test_run = TestRun(
        project_id=project.project_id, config_id=config.config_id, configuration_snapshot={}, status="completed"
    )
    db_session.add(test_run)
    db_session.commit()

    # Performance metric
    metric = PerformanceMetric(
        test_run_id=test_run.test_run_id,
        metric_name="p95_response_time",
        metric_value=142.5,
        unit="ms",
        labels={"endpoint": "/api/checkout", "method": "POST"}
    )

    # Agent execution log
    agent_exec = AgentExecution(
        project_id=project.project_id,
        test_run_id=test_run.test_run_id,
        agent_name="Result Analyzer",
        status="completed",
        input_data={"errors_count": 1},
        output_data={"root_cause": "Missing row-level lock on table accounts"}
    )

    # Report
    report = Report(
        test_run_id=test_run.test_run_id,
        report_type="html",
        storage_path="/reports/2026_test_run_001.html"
    )

    db_session.add_all([metric, agent_exec, report])
    db_session.commit()

    assert metric.metric_id is not None
    assert agent_exec.agent_execution_id is not None
    assert report.report_id is not None
    assert metric.metric_value == 142.5
    assert agent_exec.output_data["root_cause"] == "Missing row-level lock on table accounts"


def test_db_09_foreign_key_enforcement(db_session):
    """DB-10: Foreign key constraint enforcement for invalid parents."""
    non_existent_user_id = uuid.uuid4()
    project = Project(
        user_id=non_existent_user_id,
        project_name="Orphan Project",
        status="active"
    )
    db_session.add(project)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_db_10_unique_constraint_enforcement(db_session):
    """DB-11: Duplicate email rejection by UniqueConstraint."""
    email = f"unique_{uuid.uuid4().hex[:6]}@testpilot.ai"
    u1 = User(username="user1", email=email, password_hash="pw1")
    u2 = User(username="user2", email=email, password_hash="pw2")
    db_session.add(u1)
    db_session.commit()

    db_session.add(u2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_db_11_duplicate_junction_prevention(db_session):
    """DB-12: Duplicate junction assignment prevention."""
    user = User(username="admin_junc", email=f"junc_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Junction Project")
    db_session.add(project)
    db_session.commit()

    persona = Persona(project_id=project.project_id, persona_name="Bob", user_role="client")
    wf = Workflow(project_id=project.project_id, workflow_name="WF", steps=[])
    db_session.add_all([persona, wf])
    db_session.commit()

    pw1 = PersonaWorkflow(project_id=project.project_id, persona_id=persona.persona_id, workflow_id=wf.workflow_id)
    db_session.add(pw1)
    db_session.commit()

    # Attempting to assign the exact same pair again
    pw2 = PersonaWorkflow(project_id=project.project_id, persona_id=persona.persona_id, workflow_id=wf.workflow_id)
    db_session.add(pw2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_db_12_jsonb_step_structure_preservation(db_session):
    """DB-13: Preserve deeply nested JSON structure in workflow steps."""
    user = User(username="json_dev", email=f"json_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="JSON Workflow Project")
    db_session.add(project)
    db_session.commit()

    nested_steps = [
        {"step": 1, "action": "LOGIN", "credentials": {"username": "user1", "auth": "bearer"}},
        {"step": 2, "action": "MUTATE", "payload": {"items": [{"id": 101, "qty": 2}, {"id": 102, "qty": 5}]}},
        {"step": 3, "assertions": [{"field": "status", "equals": "CONFIRMED"}]}
    ]

    wf = Workflow(project_id=project.project_id, workflow_name="Complex Nested Flow", steps=nested_steps)
    db_session.add(wf)
    db_session.commit()

    fetched = db_session.query(Workflow).filter_by(workflow_id=wf.workflow_id).one()
    assert fetched.steps[1]["payload"]["items"][1]["qty"] == 5
    assert fetched.steps[2]["assertions"][0]["equals"] == "CONFIRMED"
