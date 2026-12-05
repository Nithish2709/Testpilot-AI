"""Focused tests for Phase 2.1 programmatic Locust Execution Runner."""

import importlib.util
import json
import threading
import time
import uuid
import pytest
from requests import Response
from requests.adapters import BaseAdapter
from app.execution import (
    EngineTaskSpec,
    EngineType,
    EngineUnavailableError,
    ExecutionManager,
    ExecutionRequest,
    ExecutionStatus,
    InvalidExecutionConfigError,
    LocustExecutionEngine,
    StepStatus,
    WorkflowStepSpec,
    register_locust_engine,
)


class _ControlledHTTPAdapter(BaseAdapter):
    """In-memory requests HTTP adapter capturing real Locust HttpSession calls without external network I/O."""

    def __init__(self, fail_path: str | None = None, delay_s: float = 0.002) -> None:
        self.fail_path = fail_path
        self.delay_s = delay_s
        self.lock = threading.Lock()
        self.requests_seen: list[dict] = []

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        if self.delay_s > 0:
            time.sleep(self.delay_s)

        path = request.path_url.split("?")[0]
        with self.lock:
            self.requests_seen.append({"method": request.method, "url": request.url, "path": path})

        resp = Response()
        resp.request = request
        resp.url = request.url
        resp.headers["Content-Type"] = "application/json"

        if self.fail_path and path == self.fail_path:
            resp.status_code = 500
            resp._content = json.dumps({"error": "simulated failure", "status": "error"}).encode("utf-8")
        else:
            resp.status_code = 200
            resp._content = json.dumps({"status": "ok", "method": request.method, "path": path}).encode("utf-8")
        return resp

    def close(self) -> None:
        return None


def _metric_map(result) -> dict[str, float]:
    return {m.metric_name: m.metric_value for m in result.metrics}


def test_locust_real_dependency_available_and_user_class_conversion():
    engine = LocustExecutionEngine()
    health = engine.health_check()
    assert health.available is True
    assert health.version is not None

    runtime = engine._load_locust_runtime()
    task_spec = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.LOCUST,
        persona_name="APIClient",
        virtual_users=3,
        steps=[
            WorkflowStepSpec(step_order=1, action="list_items", method="GET", target="/api/items"),
            WorkflowStepSpec(
                step_order=2,
                action="create_item",
                method="POST",
                target="/api/items",
                payload={"name": "widget"},
            ),
            WorkflowStepSpec(step_order=3, action="update_item", method="PUT", target="/api/items/1", payload={"name": "w2"}),
            WorkflowStepSpec(step_order=4, action="patch_item", method="PATCH", target="/api/items/1", payload={"active": True}),
            WorkflowStepSpec(step_order=5, action="delete_item", method="DELETE", target="/api/items/1"),
        ],
    )
    user_classes = engine._build_user_classes(runtime, [task_spec])
    assert len(user_classes) == 1
    assert user_classes[0].weight == 3
    assert len(user_classes[0].tasks) == 1


def test_locust_runner_executes_concurrent_users_and_collects_success_metrics():
    shared_adapter = _ControlledHTTPAdapter(delay_s=0.005)
    engine = LocustExecutionEngine(http_adapter_factory=lambda: shared_adapter)

    tasks = [
        EngineTaskSpec(
            workflow_id=uuid.uuid4(),
            engine_type=EngineType.LOCUST,
            persona_name="Shopper",
            virtual_users=3,
            execution_parameters={
                "min_think_time_ms": 10,
                "max_think_time_ms": 20,
                "headers": {"X-Test-Client": "TestPilot"},
            },
            steps=[
                WorkflowStepSpec(
                    step_order=1,
                    action="browse",
                    method="GET",
                    target="/api/catalog",
                    assertions=[{"type": "status_code", "expected": 200}, {"type": "json_equals", "field": "status", "expected": "ok"}],
                ),
                WorkflowStepSpec(
                    step_order=2,
                    action="checkout",
                    method="POST",
                    target="/api/checkout",
                    payload={"item_id": 42},
                    assertions=[{"type": "contains", "expected": "POST"}],
                ),
            ],
        )
    ]

    result = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=tasks,
        configuration_snapshot={"virtual_users": 3, "duration_seconds": 1, "spawn_rate": 3},
    )

    assert result.engine_type == EngineType.LOCUST
    assert result.status == ExecutionStatus.COMPLETED
    assert result.started_at is not None and result.completed_at is not None
    assert result.completed_at >= result.started_at

    metrics = _metric_map(result)
    assert metrics["total_requests"] >= 2
    assert metrics["successful_requests"] == metrics["total_requests"]
    assert metrics["failed_requests"] == 0.0
    assert metrics["error_rate"] == 0.0
    assert metrics["avg_response_time"] > 0.0
    assert metrics["min_response_time"] > 0.0
    assert metrics["max_response_time"] >= metrics["min_response_time"]
    assert metrics["throughput"] > 0.0

    # Verify HTTP methods exercised against authorized paths only
    methods_sent = {r["method"] for r in shared_adapter.requests_seen}
    assert {"GET", "POST"}.issubset(methods_sent)
    assert len(result.step_outcomes) >= 2
    assert all(o.status == StepStatus.PASSED for o in result.step_outcomes)
    assert result.metadata["virtual_users"] == 3
    assert result.metadata["spawn_rate"] == 3.0


def test_locust_runner_captures_failed_requests_and_assertion_failures():
    shared_adapter = _ControlledHTTPAdapter(fail_path="/api/broken", delay_s=0.002)
    engine = LocustExecutionEngine(http_adapter_factory=lambda: shared_adapter)

    tasks = [
        EngineTaskSpec(
            workflow_id=uuid.uuid4(),
            engine_type=EngineType.LOCUST,
            persona_name="Tester",
            virtual_users=2,
            execution_parameters={"min_think_time_ms": 10, "max_think_time_ms": 15},
            steps=[
                WorkflowStepSpec(step_order=1, action="healthy_step", method="GET", target="/api/health"),
                WorkflowStepSpec(
                    step_order=2,
                    action="failing_step",
                    method="POST",
                    target="/api/broken",
                    payload={"x": 1},
                    assertions=[{"type": "status_code", "expected": 200}],
                ),
            ],
        )
    ]

    result = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=tasks,
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 1, "spawn_rate": 2},
    )

    metrics = _metric_map(result)
    assert result.status == ExecutionStatus.COMPLETED
    assert metrics["total_requests"] >= 2
    assert metrics["failed_requests"] >= 1
    assert metrics["successful_requests"] >= 1
    assert metrics["error_rate"] > 0.0
    assert any(o.status == StepStatus.FAILED for o in result.step_outcomes)
    assert any(o.status == StepStatus.PASSED for o in result.step_outcomes)


def test_locust_runner_cancellation_stops_before_full_duration():
    shared_adapter = _ControlledHTTPAdapter(delay_s=0.01)
    engine = LocustExecutionEngine(http_adapter_factory=lambda: shared_adapter)
    run_id = uuid.uuid4()

    tasks = [
        EngineTaskSpec(
            workflow_id=uuid.uuid4(),
            engine_type=EngineType.LOCUST,
            virtual_users=2,
            steps=[WorkflowStepSpec(step_order=1, action="ping", method="GET", target="/ping")],
        )
    ]

    def _cancel_shortly():
        time.sleep(0.25)
        engine.cancel(run_id)

    t = threading.Thread(target=_cancel_shortly, daemon=True)
    t.start()
    result = engine.execute(
        test_run_id=run_id,
        target_base_url="https://authorized-app.example.com",
        tasks=tasks,
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 10, "spawn_rate": 2},
    )
    t.join(timeout=2.0)

    assert result.status == ExecutionStatus.CANCELLED
    assert result.metadata["actual_duration_seconds"] < 5.0


def test_locust_execution_manager_end_to_end_coordination():
    shared_adapter = _ControlledHTTPAdapter(delay_s=0.002)
    manager = ExecutionManager()
    register_locust_engine(manager, LocustExecutionEngine(http_adapter_factory=lambda: shared_adapter))

    req = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 1, "ramp_up_seconds": 0},
        tasks=[
            EngineTaskSpec(
                workflow_id=uuid.uuid4(),
                engine_type=EngineType.LOCUST,
                virtual_users=2,
                steps=[WorkflowStepSpec(step_order=1, action="status_check", method="GET", target="/status")],
            )
        ],
    )

    agg = manager.execute(req)
    assert agg.overall_status == ExecutionStatus.COMPLETED
    assert agg.engines_used == [EngineType.LOCUST]
    assert agg.total_checks >= 1
    assert agg.passed_checks == agg.total_checks
    assert agg.failed_checks == 0


def test_locust_runner_rejects_missing_dep_and_invalid_request_before_execution(monkeypatch):
    # Invalid SSRF request rejected before running any Locust greenlets
    engine = LocustExecutionEngine(http_adapter_factory=lambda: _ControlledHTTPAdapter())
    with pytest.raises(InvalidExecutionConfigError):
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="http://127.0.0.1:8000",
            tasks=[
                EngineTaskSpec(
                    workflow_id=uuid.uuid4(),
                    engine_type=EngineType.LOCUST,
                    virtual_users=1,
                    steps=[WorkflowStepSpec(step_order=1, action="bad", method="GET", target="/")],
                )
            ],
            configuration_snapshot={"virtual_users": 1, "duration_seconds": 1},
        )

    # Missing locust dependency raises EngineUnavailableError cleanly
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(EngineUnavailableError):
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[
                EngineTaskSpec(
                    workflow_id=uuid.uuid4(),
                    engine_type=EngineType.LOCUST,
                    virtual_users=1,
                    steps=[WorkflowStepSpec(step_order=1, action="ping", method="GET", target="/ping")],
                )
            ],
            configuration_snapshot={"virtual_users": 1, "duration_seconds": 1},
        )
