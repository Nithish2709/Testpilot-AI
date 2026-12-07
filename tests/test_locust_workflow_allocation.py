"""Focused tests for Phase 2.3 Exact Workflow-Level Virtual User Allocation."""

from collections import defaultdict
from pathlib import Path
import threading
import time
import uuid
import pytest
from pydantic import ValidationError
from app.execution import (
    EngineTaskSpec,
    EngineType,
    ExecutionManager,
    ExecutionRequest,
    ExecutionStatus,
    InvalidExecutionConfigError,
    LocustExecutionEngine,
    StepStatus,
    WorkflowStepSpec,
    register_locust_engine,
)

HARNESS_PATH = Path(__file__).resolve().with_name("locust_test_harness.py")


def _make_workflow_task(
    *,
    virtual_users: int,
    persona_name: str,
    steps: list[WorkflowStepSpec] | None = None,
    min_think_time_ms: int = 10,
    max_think_time_ms: int = 20,
) -> EngineTaskSpec:
    return EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.LOCUST,
        persona_name=persona_name,
        virtual_users=virtual_users,
        execution_parameters={
            "min_think_time_ms": min_think_time_ms,
            "max_think_time_ms": max_think_time_ms,
        },
        steps=steps
        or [
            WorkflowStepSpec(
                step_order=1,
                action=f"{persona_name.lower()}_ping",
                method="GET",
                target=f"/api/{persona_name.lower()}",
            )
        ],
    )


def _allocations_by_task_id(result) -> dict[str, dict]:
    return {entry["task_id"]: entry for entry in result.metadata["workflow_allocations"]}


def test_single_workflow_exact_virtual_user_count():
    """1. One workflow receives its exact configured virtual user count via fixed_count."""
    engine = LocustExecutionEngine(worker_entrypoint=HARNESS_PATH)
    task = _make_workflow_task(virtual_users=7, persona_name="SingleFlow")

    result = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[task],
        configuration_snapshot={"virtual_users": 7, "duration_seconds": 1, "spawn_rate": 7},
    )

    assert result.status == ExecutionStatus.COMPLETED
    assert result.metadata["allocation_mode"] == "fixed_count"
    assert result.metadata["requested_virtual_users"] == 7
    assert result.metadata["actual_spawned_virtual_users"] == 7
    assert result.metadata["spawning_completed"] is True
    assert result.metadata["allocation_verified"] is True

    by_task = _allocations_by_task_id(result)
    assert by_task[task.task_id]["requested_virtual_users"] == 7
    assert by_task[task.task_id]["actual_spawned_virtual_users"] == 7
    assert by_task[task.task_id]["started_virtual_users"] == 7
    assert by_task[task.task_id]["exact_match"] is True


def test_two_workflows_with_different_exact_allocations():
    """2. Two workflows (20 and 30 VUs) receive exact 20 and 30 users without weight approximation."""
    engine = LocustExecutionEngine(worker_entrypoint=HARNESS_PATH)
    workflow_a = _make_workflow_task(virtual_users=20, persona_name="WorkflowA")
    workflow_b = _make_workflow_task(virtual_users=30, persona_name="WorkflowB")

    result = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[workflow_a, workflow_b],
        configuration_snapshot={"virtual_users": 50, "duration_seconds": 1, "spawn_rate": 50},
    )

    assert result.status == ExecutionStatus.COMPLETED
    assert result.metadata["requested_virtual_users"] == 50
    assert result.metadata["actual_spawned_virtual_users"] == 50
    assert result.metadata["allocation_verified"] is True

    by_task = _allocations_by_task_id(result)
    assert by_task[workflow_a.task_id]["actual_spawned_virtual_users"] == 20
    assert by_task[workflow_a.task_id]["started_virtual_users"] == 20
    assert by_task[workflow_b.task_id]["actual_spawned_virtual_users"] == 30
    assert by_task[workflow_b.task_id]["started_virtual_users"] == 30


def test_three_workflows_summing_to_configured_total_with_strict_mode():
    """3. Multiple workflows summing exactly to snapshot total pass strict_allocation and execute exactly."""
    manager = ExecutionManager()
    register_locust_engine(manager, LocustExecutionEngine(worker_entrypoint=HARNESS_PATH))

    w1 = _make_workflow_task(virtual_users=3, persona_name="Browser")
    w2 = _make_workflow_task(virtual_users=5, persona_name="Buyer")
    w3 = _make_workflow_task(virtual_users=7, persona_name="Reviewer")

    req = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        configuration_snapshot={
            "virtual_users": 15,
            "duration_seconds": 1,
            "spawn_rate": 15,
            "strict_allocation": True,
        },
        tasks=[w1, w2, w3],
    )

    agg = manager.execute(req)
    assert agg.overall_status == ExecutionStatus.COMPLETED
    locust_res = agg.engine_results[EngineType.LOCUST]
    assert locust_res.metadata["actual_spawned_virtual_users"] == 15
    assert locust_res.metadata["allocation_verified"] is True
    by_task = _allocations_by_task_id(locust_res)
    assert by_task[w1.task_id]["actual_spawned_virtual_users"] == 3
    assert by_task[w2.task_id]["actual_spawned_virtual_users"] == 5
    assert by_task[w3.task_id]["actual_spawned_virtual_users"] == 7


def test_allocation_below_configured_total_policy_and_strict_rejection():
    """4. Below-total allocations spawn exact task sums by default and fail under strict policies."""
    engine = LocustExecutionEngine(worker_entrypoint=HARNESS_PATH)
    w_a = _make_workflow_task(virtual_users=4, persona_name="Reader")
    w_b = _make_workflow_task(virtual_users=6, persona_name="Writer")

    # Default ceiling mode: snapshot capacity 25 allows task sum 10, spawns ONLY 4 + 6 = 10 users (never 25)
    plan = engine.build_validated_plan(
        "https://authorized-app.example.com",
        [w_a, w_b],
        {"virtual_users": 25, "duration_seconds": 1, "spawn_rate": 10},
    )
    assert plan.virtual_users == 10
    assert plan.allocated_virtual_users == 10
    assert plan.configured_virtual_users == 25

    result = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[w_a, w_b],
        configuration_snapshot={"virtual_users": 25, "duration_seconds": 1, "spawn_rate": 10},
    )
    assert result.status == ExecutionStatus.COMPLETED
    assert result.metadata["actual_spawned_virtual_users"] == 10
    assert result.metadata["configured_virtual_users"] == 25
    assert result.metadata["under_allocated"] is True
    by_task = _allocations_by_task_id(result)
    assert by_task[w_a.task_id]["actual_spawned_virtual_users"] == 4
    assert by_task[w_b.task_id]["actual_spawned_virtual_users"] == 6

    # Strict allocation mode rejects under-allocation before execution
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration(
            "https://authorized-app.example.com",
            [w_a, w_b],
            {"virtual_users": 25, "duration_seconds": 1, "strict_allocation": True},
        )

    # Explicit locust_virtual_users budget also rejects under-allocation
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration(
            "https://authorized-app.example.com",
            [w_a, w_b],
            {"virtual_users": 25, "locust_virtual_users": 20, "duration_seconds": 1},
        )


def test_allocation_above_configured_total_rejected():
    """5. Allocations exceeding configured total or global max limit are rejected without redistribution."""
    engine = LocustExecutionEngine(worker_entrypoint=HARNESS_PATH)
    w_a = _make_workflow_task(virtual_users=20, persona_name="FlowA")
    w_b = _make_workflow_task(virtual_users=35, persona_name="FlowB")

    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration(
            "https://authorized-app.example.com",
            [w_a, w_b],
            {"virtual_users": 50, "duration_seconds": 10},
        )

    with pytest.raises(ValidationError):
        ExecutionRequest(
            test_run_id=uuid.uuid4(),
            project_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            configuration_snapshot={"virtual_users": 50, "duration_seconds": 10},
            tasks=[w_a, w_b],
        )

    # Aggregate exceeding MAX_VIRTUAL_USERS (500) even when snapshot virtual_users is omitted
    huge_a = _make_workflow_task(virtual_users=300, persona_name="HugeA")
    huge_b = _make_workflow_task(virtual_users=250, persona_name="HugeB")
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration(
            "https://authorized-app.example.com",
            [huge_a, huge_b],
            {"duration_seconds": 10},
        )


def test_invalid_or_zero_workflow_allocations_rejected():
    """6. Zero, negative, boolean, and over-limit workflow allocations are rejected."""
    for invalid_vu in (0, -3, 501):
        with pytest.raises(ValidationError):
            EngineTaskSpec(
                workflow_id=uuid.uuid4(),
                engine_type=EngineType.LOCUST,
                virtual_users=invalid_vu,
                steps=[WorkflowStepSpec(step_order=1, action="ping", method="GET", target="/ping")],
            )

    engine = LocustExecutionEngine(worker_entrypoint=HARNESS_PATH)
    # Bypass Pydantic via model_construct to ensure LocustExecutionEngine also rejects directly
    for bad_vu in (0, -1, True, 501):
        constructed = EngineTaskSpec.model_construct(
            task_id=str(uuid.uuid4()),
            workflow_id=uuid.uuid4(),
            engine_type=EngineType.LOCUST,
            persona_name="BypassTest",
            virtual_users=bad_vu,
            steps=[WorkflowStepSpec(step_order=1, action="ping", method="GET", target="/ping")],
            execution_parameters={},
        )
        with pytest.raises(InvalidExecutionConfigError):
            engine.validate_configuration(
                "https://authorized-app.example.com",
                [constructed],
                {"virtual_users": 10, "duration_seconds": 5},
            )


def test_actual_spawned_counts_distinguished_from_requested_on_early_stop():
    """7. Slow-ramping run stopped early reports actual partial Locust counts, never copying requested totals."""
    engine = LocustExecutionEngine(worker_entrypoint=HARNESS_PATH, grace_period_seconds=5.0)
    run_id = uuid.uuid4()
    w1 = _make_workflow_task(virtual_users=8, persona_name="SlowA")
    w2 = _make_workflow_task(virtual_users=8, persona_name="SlowB")

    cancelled_flag = {"done": False}

    def _cancel_mid_ramp():
        for _ in range(200):
            if run_id in engine.active_run_ids():
                time.sleep(1.0)
                cancelled_flag["done"] = engine.cancel(run_id)
                return
            time.sleep(0.05)

    t = threading.Thread(target=_cancel_mid_ramp, daemon=True)
    t.start()
    result = engine.execute(
        test_run_id=run_id,
        target_base_url="https://authorized-app.example.com",
        tasks=[w1, w2],
        configuration_snapshot={"virtual_users": 16, "duration_seconds": 20, "spawn_rate": 2},
    )
    t.join(timeout=5.0)

    assert cancelled_flag["done"] is True
    assert result.status == ExecutionStatus.CANCELLED
    assert result.metadata["requested_virtual_users"] == 16
    assert result.metadata["spawning_completed"] is False
    assert result.metadata["allocation_verified"] is False
    assert result.metadata["actual_spawned_virtual_users"] < 16


def test_sequential_step_execution_and_think_time_preserved():
    """8. Multiple fixed_count workflows execute their SequentialTaskSet steps in strict step_order."""
    engine = LocustExecutionEngine(worker_entrypoint=HARNESS_PATH, max_recorded_step_outcomes=1000)

    flow_a = _make_workflow_task(
        virtual_users=2,
        persona_name="Checkout",
        min_think_time_ms=25,
        max_think_time_ms=40,
        # Intentionally pass steps unsorted by step_order to verify SequentialTaskSet sorting
        steps=[
            WorkflowStepSpec(step_order=3, action="pay", method="POST", target="/api/pay", payload={"ok": True}),
            WorkflowStepSpec(step_order=1, action="login", method="POST", target="/api/login", payload={"u": "a"}),
            WorkflowStepSpec(step_order=2, action="cart", method="GET", target="/api/cart"),
        ],
    )
    flow_b = _make_workflow_task(
        virtual_users=3,
        persona_name="Admin",
        min_think_time_ms=25,
        max_think_time_ms=40,
        steps=[
            WorkflowStepSpec(step_order=1, action="audit", method="GET", target="/api/audit"),
            WorkflowStepSpec(step_order=2, action="export", method="POST", target="/api/export", payload={"fmt": "csv"}),
        ],
    )

    result = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[flow_a, flow_b],
        configuration_snapshot={"virtual_users": 5, "duration_seconds": 1, "spawn_rate": 5},
    )

    assert result.status == ExecutionStatus.COMPLETED
    assert result.metadata["allocation_verified"] is True

    by_task = _allocations_by_task_id(result)
    assert by_task[flow_a.task_id]["actual_spawned_virtual_users"] == 2
    assert by_task[flow_b.task_id]["actual_spawned_virtual_users"] == 3

    outcomes_by_task = defaultdict(list)
    for outcome in result.step_outcomes:
        assert outcome.status == StepStatus.PASSED
        outcomes_by_task[outcome.task_id].append(outcome.test_name)

    assert any("Checkout:1:login" in name for name in outcomes_by_task[flow_a.task_id])
    assert any("Checkout:2:cart" in name for name in outcomes_by_task[flow_a.task_id])
    assert any("Checkout:3:pay" in name for name in outcomes_by_task[flow_a.task_id])

    # Verify first complete pass per task strictly starts with step 1 before 2 before 3
    first_login = next(i for i, n in enumerate(outcomes_by_task[flow_a.task_id]) if "Checkout:1:login" in n)
    first_cart = next(i for i, n in enumerate(outcomes_by_task[flow_a.task_id]) if "Checkout:2:cart" in n)
    first_pay = next(i for i, n in enumerate(outcomes_by_task[flow_a.task_id]) if "Checkout:3:pay" in n)
    assert first_login < first_cart < first_pay

    first_audit = next(i for i, n in enumerate(outcomes_by_task[flow_b.task_id]) if "Admin:1:audit" in n)
    first_export = next(i for i, n in enumerate(outcomes_by_task[flow_b.task_id]) if "Admin:2:export" in n)
    assert first_audit < first_export
