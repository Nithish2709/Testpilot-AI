"""Unit tests for Phase 1.2 Locust Engine Adapter Foundation."""

import importlib.metadata
import importlib.util
from types import SimpleNamespace
import uuid
import pytest
from app.execution import (
    EngineTaskSpec,
    EngineType,
    EngineUnavailableError,
    ExecutionEngine,
    ExecutionManager,
    ExecutionRequest,
    InvalidExecutionConfigError,
    LocustExecutionEngine,
    WorkflowStepSpec,
    register_locust_engine,
)


def _valid_locust_task(**overrides) -> EngineTaskSpec:
    defaults = dict(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.LOCUST,
        virtual_users=25,
        steps=[
            WorkflowStepSpec(
                step_order=1,
                action="list_projects",
                method="GET",
                target="/api/v1/projects",
            ),
            WorkflowStepSpec(
                step_order=2,
                action="create_project",
                method="POST",
                target="/api/v1/projects",
                payload={"name": "Load Test Project"},
            ),
        ],
    )
    defaults.update(overrides)
    return EngineTaskSpec(**defaults)


def test_locust_engine_identification():
    engine = LocustExecutionEngine()
    assert isinstance(engine, ExecutionEngine)
    assert engine.engine_type == EngineType.LOCUST
    assert "Locust" in engine.engine_name


def test_locust_health_check_missing_dependency(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    engine = LocustExecutionEngine()
    health = engine.health_check()

    assert health.engine_type == EngineType.LOCUST
    assert health.available is False
    assert health.version is None
    assert "not installed" in health.details.get("reason", "").lower()


def test_locust_health_check_when_dependency_present(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: SimpleNamespace(name=name))
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "2.32.0")

    engine = LocustExecutionEngine()
    health = engine.health_check()

    assert health.engine_type == EngineType.LOCUST
    assert health.available is True
    assert health.version == "2.32.0"


def test_locust_valid_configuration_builds_declarative_plan():
    engine = LocustExecutionEngine()
    task = _valid_locust_task(
        execution_parameters={
            "required_parameters": ["name"],
            "require_payload": True,
        }
    )
    snap = {"virtual_users": 50, "duration_seconds": 120, "ramp_up_seconds": 10, "spawn_rate": 5.0}

    plan = engine.build_validated_plan("https://target.example.com", [task], snap)
    assert plan.target_base_url == "https://target.example.com"
    assert plan.virtual_users == 25
    assert plan.allocated_virtual_users == 25
    assert plan.configured_virtual_users == 50
    assert plan.duration_seconds == 120
    assert plan.ramp_up_seconds == 10
    assert plan.spawn_rate == 5.0
    assert plan.tasks_count == 1

    # Direct validate_configuration succeeds cleanly without raising
    engine.validate_configuration("https://target.example.com", [task], snap)


def test_locust_invalid_configurations_rejected():
    engine = LocustExecutionEngine()
    base_snap = {"virtual_users": 50, "duration_seconds": 60, "ramp_up_seconds": 10}

    # 1. SSRF / localhost URL blocked
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("http://127.0.0.1:8000", [_valid_locust_task()], base_snap)

    # 2. Missing duration_seconds
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://target.example.com", [_valid_locust_task()], {"virtual_users": 25})

    # 3. Invalid spawn_rate (zero or exceeding max 500)
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration(
            "https://target.example.com",
            [_valid_locust_task()],
            {"virtual_users": 25, "duration_seconds": 60, "spawn_rate": 0},
        )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration(
            "https://target.example.com",
            [_valid_locust_task()],
            {"virtual_users": 25, "duration_seconds": 60, "spawn_rate": 999},
        )

    # 4. Wrong engine_type in task
    wrong_task = _valid_locust_task(engine_type=EngineType.PLAYWRIGHT)
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://target.example.com", [wrong_task], base_snap)

    # 5. Missing or invalid HTTP method
    bad_method_task = _valid_locust_task(
        steps=[WorkflowStepSpec(step_order=1, action="bad_step", method="EXEC", target="/api/test")]
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://target.example.com", [bad_method_task], base_snap)

    # 6. Cross-origin absolute step target rejected
    cross_origin_task = _valid_locust_task(
        steps=[WorkflowStepSpec(step_order=1, action="pivot", method="GET", target="https://evil.other.com/steal")]
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://target.example.com", [cross_origin_task], base_snap)

    # 7. Missing required request parameters
    missing_param_task = _valid_locust_task(
        steps=[WorkflowStepSpec(step_order=1, action="create", method="POST", target="/api/items", payload={"foo": "bar"})],
        execution_parameters={"required_parameters": ["account_id"]},
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://target.example.com", [missing_param_task], base_snap)


def test_locust_execute_raises_unavailable_when_locust_missing(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    engine = LocustExecutionEngine()

    with pytest.raises(EngineUnavailableError):
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://target.example.com",
            tasks=[_valid_locust_task()],
            configuration_snapshot={"virtual_users": 25, "duration_seconds": 60},
        )


def test_locust_registration_and_manager_validation_compatibility(monkeypatch):
    manager = ExecutionManager()
    engine = register_locust_engine(manager)
    assert manager.list_engines() == [EngineType.LOCUST]
    assert manager.get_engine(EngineType.LOCUST) is engine

    req = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://target.example.com",
        configuration_snapshot={"virtual_users": 30, "duration_seconds": 90, "ramp_up_seconds": 15},
        tasks=[_valid_locust_task(virtual_users=30)],
    )

    # When locust package is missing, manager pre-flight blocks before execution
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(EngineUnavailableError):
        manager.validate_request(req)

    # When locust package is available, manager validation succeeds cleanly without starting execution
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: SimpleNamespace(name=name))
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "2.32.0")
    required = manager.validate_request(req)
    assert required == [EngineType.LOCUST]
