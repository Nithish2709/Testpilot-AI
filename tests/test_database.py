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
    WorkflowVersion,
    WorkflowExecution,
    RequirementWorkflow,
    PersonaWorkflow,
    TestConfiguration,
    TestConfigurationTemplate,
    TestRun,
    SimulationTask,
    TestResult,
    PerformanceMetric,
    Defect,
    DefectTestResult,
    Evidence,
    AgentExecution,
    Report,
)

# Prevent Pytest from treating ORM models as test classes
TestConfiguration.__test__ = False
TestConfigurationTemplate.__test__ = False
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


def test_db_02_multiple_projects_target_one_app(db_session):
    """DB-02: TargetApplication registration and Project association (One Project -> Exactly One TargetApplication)."""
    user = User(
        username="dev_owner",
        email=f"owner_{uuid.uuid4().hex[:6]}@testpilot.ai",
        password_hash="hash"
    )
    db_session.add(user)
    db_session.commit()

    # TargetApplication is registered independently (Decision 1 & 11)
    app = Application(
        owner_id=user.user_id,
        application_name="Web Storefront",
        application_url="https://storefront.test.local",
        application_type="web"
    )
    db_session.add(app)
    db_session.commit()

    # Multiple projects can target this same application (Decision 1)
    project1 = Project(user_id=user.user_id, application_id=app.application_id, project_name="Functional Project")
    project2 = Project(user_id=user.user_id, application_id=app.application_id, project_name="Concurrency Project")
    db_session.add_all([project1, project2])
    db_session.commit()

    assert app.application_id is not None
    assert project1.application_id == app.application_id
    assert project2.application_id == app.application_id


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


def test_db_13_target_application_independent_registration(db_session):
    """Decision 1 & 11: Application registration independent of project creation; multiple projects target one app."""
    user = User(username="app_owner", email=f"owner_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    # Application registered independently
    target_app = Application(
        owner_id=user.user_id,
        application_name="Autonomous Bank API",
        application_url="https://bank.internal.test",
        application_type="api",
    )
    db_session.add(target_app)
    db_session.commit()

    # Two separate projects target this application
    proj_load = Project(user_id=user.user_id, application_id=target_app.application_id, project_name="Bank Load Tests")
    proj_sec = Project(user_id=user.user_id, application_id=target_app.application_id, project_name="Bank Security Tests")
    db_session.add_all([proj_load, proj_sec])
    db_session.commit()

    assert target_app.application_id is not None
    assert proj_load.application_id == target_app.application_id
    assert proj_sec.application_id == target_app.application_id


def test_db_14_workflow_versioning_and_execution_tracking(db_session):
    """Decision 5: Workflows versioned using Workflows, Workflow_Versions, and Workflow_Executions."""
    user = User(username="wf_dev", email=f"wf_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Versioned Workflows Project")
    db_session.add(project)
    db_session.commit()

    # Parent workflow
    workflow = Workflow(project_id=project.project_id, workflow_name="Checkout Flow", steps=[])
    db_session.add(workflow)
    db_session.commit()

    # Workflow Version 1
    ver1 = WorkflowVersion(
        workflow_id=workflow.workflow_id,
        version_number=1,
        steps=[{"step": 1, "action": "ADD_TO_CART"}, {"step": 2, "action": "PAY"}],
        changelog="Initial baseline checkout flow",
        status="active"
    )
    # Workflow Version 2
    ver2 = WorkflowVersion(
        workflow_id=workflow.workflow_id,
        version_number=2,
        steps=[{"step": 1, "action": "ADD_TO_CART"}, {"step": 2, "action": "APPLY_COUPON"}, {"step": 3, "action": "PAY"}],
        changelog="Added coupon step",
        status="active"
    )
    db_session.add_all([ver1, ver2])
    db_session.commit()

    # Test run executing Version 2
    config = TestConfiguration(
        project_id=project.project_id,
        config_name="Checkout Load Test",
        virtual_users=50,
        duration_seconds=120,
        test_type="load",
    )
    db_session.add(config)
    db_session.commit()

    test_run = TestRun(
        project_id=project.project_id,
        config_id=config.config_id,
        configuration_snapshot={"virtual_users": 50, "duration": 120, "version_pinned": 2},
        status="running"
    )
    db_session.add(test_run)
    db_session.commit()

    # Concrete workflow execution referencing exact version 2
    execution = WorkflowExecution(
        test_run_id=test_run.test_run_id,
        version_id=ver2.version_id,
        virtual_user_index=1,
        engine_type="locust",
        status="completed",
        execution_log={"steps_completed": 3, "total_latency_ms": 284}
    )
    db_session.add(execution)
    db_session.commit()

    assert execution.execution_id is not None
    assert execution.version_id == ver2.version_id
    assert ver2.version_number == 2


def test_db_15_defect_test_result_many_to_many_junction(db_session):
    """Decision 4: Defect and TestResult have a many-to-many relationship via Defect_TestResults."""
    user = User(username="defect_lead", email=f"def_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Race Condition Study")
    db_session.add(project)
    db_session.commit()

    config = TestConfiguration(
        project_id=project.project_id,
        config_name="Concurrency Check",
        virtual_users=100,
        duration_seconds=60,
        test_type="stress",
    )
    db_session.add(config)
    db_session.commit()

    test_run = TestRun(
        project_id=project.project_id,
        config_id=config.config_id,
        configuration_snapshot={"vus": 100},
        status="completed"
    )
    db_session.add(test_run)
    db_session.commit()

    # Two concurrent test results detecting a collision
    result_thread_a = TestResult(
        test_run_id=test_run.test_run_id,
        test_name="Allocate Seat 4B (Thread A)",
        status="failed",
        error_message="Seat already reserved"
    )
    result_thread_b = TestResult(
        test_run_id=test_run.test_run_id,
        test_name="Allocate Seat 4B (Thread B)",
        status="failed",
        error_message="Seat reservation collision"
    )
    db_session.add_all([result_thread_a, result_thread_b])
    db_session.commit()

    # A single shared race-condition defect
    defect = Defect(
        test_run_id=test_run.test_run_id,
        title="Double Allocation Race Condition on Seat 4B",
        description="Concurrent threads simultaneously claimed Seat 4B without row lock.",
        severity="critical",
        status="open"
    )
    db_session.add(defect)
    db_session.commit()

    # Correlate both results with this defect via DefectTestResult
    link_a = DefectTestResult(defect_id=defect.defect_id, result_id=result_thread_a.result_id)
    link_b = DefectTestResult(defect_id=defect.defect_id, result_id=result_thread_b.result_id)
    db_session.add_all([link_a, link_b])
    db_session.commit()

    # Evidence originating from result_thread_a and supporting defect
    evidence = Evidence(
        test_run_id=test_run.test_run_id,
        result_id=result_thread_a.result_id,
        defect_id=defect.defect_id,
        evidence_type="http_trace",
        storage_path="/artifacts/traces/seat_4b_collision.json",
        content_type="application/json"
    )
    db_session.add(evidence)
    db_session.commit()

    linked = db_session.query(DefectTestResult).filter_by(defect_id=defect.defect_id).all()
    assert len(linked) == 2
    assert evidence.result_id == result_thread_a.result_id
    assert evidence.defect_id == defect.defect_id


def test_db_16_test_configuration_template_and_immutable_snapshot(db_session):
    """Decision 2: Reusable TestConfigurationTemplate is separate from immutable TestRunConfiguration snapshot."""
    user = User(username="template_owner", email=f"tmpl_{uuid.uuid4().hex[:6]}@testpilot.ai", password_hash="hash")
    db_session.add(user)
    db_session.commit()

    project = Project(user_id=user.user_id, project_name="Template Snapshot Project")
    db_session.add(project)
    db_session.commit()

    # Reusable Template
    template = TestConfigurationTemplate(
        project_id=project.project_id,
        config_name="Soak Profile High Load",
        virtual_users=250,
        duration_seconds=3600,
        test_type="soak",
        ramp_up_seconds=300
    )
    db_session.add(template)
    db_session.commit()

    # TestRun executing with snapshot
    frozen_config = {
        "virtual_users": template.virtual_users,
        "duration_seconds": template.duration_seconds,
        "test_type": template.test_type,
        "ramp_up_seconds": template.ramp_up_seconds,
        "frozen_timestamp": "2026-11-30T09:50:00Z"
    }
    test_run = TestRun(
        project_id=project.project_id,
        config_id=template.config_id,
        configuration_snapshot=frozen_config,
        status="running"
    )
    db_session.add(test_run)
    db_session.commit()

    # Even if the template is subsequently modified, the TestRun retains its immutable snapshot
    template.virtual_users = 400
    db_session.commit()

    run_record = db_session.query(TestRun).filter_by(test_run_id=test_run.test_run_id).one()
    assert run_record.configuration_snapshot["virtual_users"] == 250
    assert template.virtual_users == 400
