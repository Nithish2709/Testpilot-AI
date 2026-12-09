"""Focused unit tests for Phase 3.1 Playwright Browser Engine Foundation."""

import importlib.metadata
import importlib.util
import subprocess
import sys
from types import SimpleNamespace
import uuid
import pytest
from pydantic import ValidationError
from app.execution import (
    BrowserAction,
    BrowserScreenshotConfig,
    BrowserStepSpec,
    BrowserType,
    EngineTaskSpec,
    EngineType,
    EngineUnavailableError,
    ExecutionEngine,
    ExecutionManager,
    ExecutionRequest,
    ExecutionStatus,
    InvalidExecutionConfigError,
    LocatorStrategy,
    PlaywrightExecutionEngine,
    WorkflowStepSpec,
    register_playwright_engine,
)


def _full_browser_steps() -> list[BrowserStepSpec]:
    return [
        BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/login"),
        BrowserStepSpec(
            step_order=2,
            action=BrowserAction.WAIT_FOR_ELEMENT,
            locator_strategy=LocatorStrategy.TEST_ID,
            locator_value="login-form",
        ),
        BrowserStepSpec(
            step_order=3,
            action=BrowserAction.FILL,
            locator_strategy=LocatorStrategy.LABEL,
            locator_value="Email",
            input_value="tester@example.com",
        ),
        BrowserStepSpec(
            step_order=4,
            action=BrowserAction.SELECT,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="select#role",
            input_value="admin",
        ),
        BrowserStepSpec(
            step_order=5,
            action=BrowserAction.CHECK,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#remember-me",
        ),
        BrowserStepSpec(
            step_order=6,
            action=BrowserAction.UNCHECK,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#newsletter",
        ),
        BrowserStepSpec(
            step_order=7,
            action=BrowserAction.CLICK,
            locator_strategy=LocatorStrategy.ROLE,
            locator_value="button[name='Sign In']",
        ),
        BrowserStepSpec(
            step_order=8,
            action=BrowserAction.ASSERT_VISIBLE,
            locator_strategy=LocatorStrategy.PLACEHOLDER,
            locator_value="Search projects",
        ),
        BrowserStepSpec(
            step_order=9,
            action=BrowserAction.ASSERT_TEXT,
            locator_strategy=LocatorStrategy.XPATH,
            locator_value="//h1",
            expected_value="Dashboard",
        ),
        BrowserStepSpec(
            step_order=10,
            action=BrowserAction.SCREENSHOT,
            screenshot=BrowserScreenshotConfig(enabled=True, full_page=True, name="dashboard-loaded"),
        ),
    ]


def _valid_playwright_task(**overrides) -> EngineTaskSpec:
    defaults = dict(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=2,
        steps=_full_browser_steps(),
    )
    defaults.update(overrides)
    return EngineTaskSpec(**defaults)


def test_playwright_engine_identification():
    """1. Verify PlaywrightExecutionEngine identity and ExecutionEngine ABC conformance."""
    engine = PlaywrightExecutionEngine()
    assert isinstance(engine, ExecutionEngine)
    assert engine.engine_type == EngineType.PLAYWRIGHT
    assert "Playwright" in engine.engine_name
    assert engine.cancel(uuid.uuid4()) is False


def test_playwright_dependency_availability_check(monkeypatch):
    """2. Verify health_check validates BOTH Python package and selected browser binary."""
    engine = PlaywrightExecutionEngine(
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False}
    )
    real_health = engine.health_check()
    assert real_health.engine_type == EngineType.PLAYWRIGHT
    assert real_health.available is True
    assert real_health.version is not None
    assert real_health.details["workflow_execution_implemented"] is True

    # Merely having the Python package without an installed binary must NOT claim available=True
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: SimpleNamespace(name=name))
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "1.49.1")
    engine_no_origin = PlaywrightExecutionEngine()
    missing_bin_health = engine_no_origin.health_check()
    assert missing_bin_health.available is False
    assert missing_bin_health.version == "1.49.1"
    assert missing_bin_health.details["error_code"] == "BROWSER_BINARY_MISSING"

    # When both package and browser binary are confirmed present
    assert engine.health_check().available is True
    assert engine.health_check().version == "1.49.1"
    assert set(engine.health_check().details["supported_browsers"]) == {"chromium", "firefox", "webkit"}


def test_playwright_registration_and_unregistration():
    """3. Verify clean registration and unregistration with ExecutionManager."""
    manager = ExecutionManager()
    assert manager.list_engines() == []

    engine = register_playwright_engine(manager)
    assert manager.list_engines() == [EngineType.PLAYWRIGHT]
    assert manager.get_engine(EngineType.PLAYWRIGHT) is engine

    manager.unregister_engine(EngineType.PLAYWRIGHT)
    assert manager.list_engines() == []


def test_valid_browser_configurations_across_supported_engines():
    """4. Verify valid browser types, timeouts, context caps, and step contracts build a plan."""
    engine = PlaywrightExecutionEngine()
    task = _valid_playwright_task(virtual_users=3)

    for btype in ("chromium", "firefox", "webkit"):
        snap = {
            "browser_type": btype,
            "headless": True,
            "navigation_timeout_ms": 45000,
            "action_timeout_ms": 15000,
            "max_browser_contexts": 5,
            "isolate_contexts_per_run": True,
        }
        plan = engine.build_validated_plan("https://authorized-app.example.com", [task], snap)
        assert plan.browser_type == BrowserType(btype)
        assert plan.headless is True
        assert plan.navigation_timeout_ms == 45000
        assert plan.action_timeout_ms == 15000
        assert plan.max_browser_contexts == 5
        assert plan.allocated_contexts == 3
        assert plan.isolate_contexts_per_run is True
        assert plan.tasks_count == 1
        assert plan.total_steps_count == 10

    # Also verify WorkflowStepSpec coercion into validated browser steps
    coerced_task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=1,
        steps=[
            WorkflowStepSpec(step_order=1, action="navigate", target="https://authorized-app.example.com/home"),
            WorkflowStepSpec(
                step_order=2,
                action="assert_visible",
                payload={"locator_strategy": "text", "locator_value": "Welcome"},
            ),
        ],
    )
    coerced_plan = engine.build_validated_plan(
        "https://authorized-app.example.com",
        [coerced_task],
        {"browser_type": "chromium", "headless": False},
    )
    assert coerced_plan.headless is False
    assert coerced_plan.total_steps_count == 2


def test_invalid_browser_configurations_rejected():
    """5. Verify unsupported browsers, bad timeouts, context limits, step caps, and non-isolated contexts fail."""
    engine = PlaywrightExecutionEngine()
    base_task = _valid_playwright_task(virtual_users=2)

    bad_snapshots = [
        {"browser_type": "safari"},
        {"browser_type": 123},
        {"headless": "true"},
        {"navigation_timeout_ms": 100},
        {"navigation_timeout_ms": 999999},
        {"action_timeout_ms": 50},
        {"action_timeout_ms": 90000},
        {"max_browser_contexts": 0},
        {"max_browser_contexts": 50},
        {"max_browser_contexts": 1},  # task asks for 2 contexts
        {"virtual_users": 1},  # task asks for 2 contexts
        {"isolate_contexts_per_run": False},
    ]
    for snap in bad_snapshots:
        with pytest.raises(InvalidExecutionConfigError):
            engine.validate_configuration("https://authorized-app.example.com", [base_task], snap)

    # Wrong engine_type rejected
    wrong_engine_task = _valid_playwright_task(engine_type=EngineType.LOCUST)
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [wrong_engine_task], {})

    # Context count > 20 rejected
    too_many_contexts = _valid_playwright_task(virtual_users=25)
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [too_many_contexts], {})

    # Exceeding MAX_WORKFLOW_STEPS (100) rejected
    many_steps = [BrowserStepSpec(step_order=i, action=BrowserAction.SCREENSHOT) for i in range(1, 102)]
    too_many_steps_task = _valid_playwright_task(steps=many_steps)
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [too_many_steps_task], {})

    # Duplicate step_order rejected
    dup_steps_task = _valid_playwright_task(
        steps=[
            BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/a"),
            BrowserStepSpec(step_order=1, action=BrowserAction.SCREENSHOT),
        ]
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [dup_steps_task], {})


def test_browser_action_contract_validation_and_code_execution_blocked():
    """6. Verify strict action contracts block arbitrary fields, script URIs, code evaluation, and traversal."""
    # Extra arbitrary code fields forbidden by ConfigDict(extra="forbid")
    with pytest.raises(ValidationError):
        BrowserStepSpec(step_order=1, action="click", locator_strategy="css", locator_value="#btn", script="alert(1)")

    # Unsupported / arbitrary script action rejected
    with pytest.raises(ValidationError):
        BrowserStepSpec(step_order=1, action="evaluate_js", url="/")

    engine = PlaywrightExecutionEngine()
    script_workflow_task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=1,
        steps=[WorkflowStepSpec(step_order=1, action="click", payload={"locator_strategy": "css", "locator_value": "#go", "code": "os.system('id')"})],
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [script_workflow_task], {})

    # Script URI and inline eval payloads blocked
    with pytest.raises(ValidationError):
        BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="javascript:alert(1)")

    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.CLICK,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="eval(document.cookie)",
        )

    # Path traversal in screenshot filename blocked
    with pytest.raises(ValidationError):
        BrowserScreenshotConfig(enabled=True, name="../secrets")


def test_missing_action_specific_parameters_rejected():
    """7. Verify missing required parameters per browser action fail Pydantic and engine validation."""
    with pytest.raises(ValidationError):
        BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE)  # missing url

    for action in (
        BrowserAction.CLICK,
        BrowserAction.CHECK,
        BrowserAction.UNCHECK,
        BrowserAction.WAIT_FOR_ELEMENT,
        BrowserAction.ASSERT_VISIBLE,
    ):
        with pytest.raises(ValidationError):
            BrowserStepSpec(step_order=1, action=action)  # missing locator

    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.FILL,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#email",
        )  # missing input_value

    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.SELECT,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#country",
            input_value="",
        )  # empty select value

    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.ASSERT_TEXT,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="h1",
        )  # missing expected_value

    # Coerced WorkflowStepSpec missing action parameters also rejected
    engine = PlaywrightExecutionEngine()
    bad_coerced = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        steps=[WorkflowStepSpec(step_order=1, action="fill", payload={"locator_strategy": "css", "locator_value": "#pw"})],
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [bad_coerced], {})


def test_invalid_locator_strategies_rejected():
    """8. Verify unsupported locator strategies and half-specified locators are rejected."""
    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.CLICK,
            locator_strategy="dom_eval",
            locator_value="#submit",
        )

    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.CLICK,
            locator_strategy=LocatorStrategy.CSS,
            locator_value=None,
        )

    engine = PlaywrightExecutionEngine()
    bad_locator_task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        steps=[
            WorkflowStepSpec(
                step_order=1,
                action="click",
                payload={"locator_strategy": "unsafe_script", "locator_value": "btn"},
            )
        ],
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [bad_locator_task], {})


def test_unauthorized_navigation_and_ssrf_rejected():
    """9. Verify SSRF targets, cross-origin URLs, protocol-relative URLs, and non-rooted paths are blocked."""
    engine = PlaywrightExecutionEngine()
    safe_task = _valid_playwright_task()

    # SSRF loopback/private target_base_url blocked
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("http://127.0.0.1:8000", [safe_task], {})

    # Cross-origin navigation rejected
    cross_origin_task = _valid_playwright_task(
        steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="https://evil.other.com/phish")]
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [cross_origin_task], {})

    # Protocol-relative URL rejected
    with pytest.raises(ValidationError):
        BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="//evil.other.com/phish")

    # Relative path without leading slash rejected
    relative_bad_task = _valid_playwright_task(
        steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="dashboard")]
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [relative_bad_task], {})


def test_execution_result_contract_compatibility_and_no_secret_leakage(caplog, tmp_path):
    """10. Verify execute() coordinates via ExecutionManager cleanly without leaking secrets."""
    fake_worker = tmp_path / "echo_pw_worker.py"
    fake_worker.write_text(
        """
import argparse, json
from datetime import datetime, timezone
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--input", required=True)
parser.add_argument("--output", required=True)
parser.add_argument("--stop-flag", required=True)
args = parser.parse_args()

plan = json.loads(Path(args.input).read_text(encoding="utf-8"))
now = datetime.now(timezone.utc).isoformat()
Path(args.output).write_text(json.dumps({
    "success": True,
    "status": "completed",
    "started_at": now,
    "completed_at": now,
    "step_outcomes": [
        {
            "task_id": plan["tasks"][0]["task_id"],
            "step_id": s["step_id"],
            "step_order": s["step_order"],
            "test_name": f"pw:{s['step_order']}:{s['action']}",
            "status": "passed",
            "latency_ms": 1.0,
            "started_at": now,
            "completed_at": now,
            "executed_at": now,
        }
        for s in plan["tasks"][0]["steps"]
    ],
    "metrics": [{"metric_name": "browser_contexts_created", "metric_value": 2.0, "unit": "count", "labels": {"browser_type": "chromium"}}],
    "metadata": {
        "runtime_ready": True,
        "workflow_execution_implemented": True,
        "contexts_created": 2,
        "contexts_closed": 2,
        "total_steps": len(plan["tasks"][0]["steps"]),
        "successful_steps": len(plan["tasks"][0]["steps"]),
        "failed_steps": 0,
        "skipped_steps": 0,
    },
}), encoding="utf-8")
""",
        encoding="utf-8",
    )

    manager = ExecutionManager()
    engine = PlaywrightExecutionEngine(
        worker_entrypoint=fake_worker,
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    register_playwright_engine(manager, engine)

    secret_val = "SuperSecretPassword!999"
    secret_task = _valid_playwright_task(
        steps=[
            BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/login"),
            BrowserStepSpec(
                step_order=2,
                action=BrowserAction.FILL,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#password",
                input_value=secret_val,
            ),
        ]
    )

    direct_res = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[secret_task],
        configuration_snapshot={"browser_type": "chromium", "headless": True},
    )
    assert direct_res.status == ExecutionStatus.COMPLETED
    assert direct_res.metadata["runtime_ready"] is True
    assert direct_res.metadata["workflow_execution_implemented"] is True

    req = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        configuration_snapshot={"virtual_users": 2, "browser_type": "chromium"},
        tasks=[secret_task],
    )
    agg = manager.execute(req)
    assert agg.overall_status == ExecutionStatus.COMPLETED
    assert agg.engines_used == [EngineType.PLAYWRIGHT]
    assert agg.engine_results[EngineType.PLAYWRIGHT].status == ExecutionStatus.COMPLETED
    assert secret_val not in str(agg.model_dump())
    assert secret_val not in caplog.text


def test_missing_playwright_dependency_handling(monkeypatch):
    """11. Verify missing Playwright dependency degrades cleanly in health_check and blocks execution."""
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)

    manager = ExecutionManager()
    engine = register_playwright_engine(manager)
    health = engine.health_check()

    assert health.engine_type == EngineType.PLAYWRIGHT
    assert health.available is False
    assert health.version is None
    assert "not installed" in health.details.get("reason", "").lower()

    req = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[_valid_playwright_task(virtual_users=1)],
    )
    with pytest.raises(EngineUnavailableError):
        manager.validate_request(req)

    with pytest.raises(EngineUnavailableError):
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[_valid_playwright_task(virtual_users=1)],
            configuration_snapshot={},
        )


def test_importing_execution_package_does_not_eagerly_import_playwright():
    """12. Verify importing app.execution, registering, health_check, and validation never import playwright."""
    script = """
import sys
import uuid
import app.execution
from app.execution import (
    BrowserAction,
    BrowserStepSpec,
    EngineTaskSpec,
    EngineType,
    ExecutionManager,
    PlaywrightExecutionEngine,
    register_playwright_engine,
)

manager = ExecutionManager()
engine = register_playwright_engine(manager)
health = engine.health_check()
task = EngineTaskSpec(
    workflow_id=uuid.uuid4(),
    engine_type=EngineType.PLAYWRIGHT,
    virtual_users=1,
    steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
)
engine.validate_configuration("https://authorized-app.example.com", [task], {"browser_type": "chromium"})

assert "playwright" not in sys.modules, f"playwright was imported eagerly: {list(sys.modules.keys())}"
print("LAZY_IMPORT_OK")
"""
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert "LAZY_IMPORT_OK" in proc.stdout
