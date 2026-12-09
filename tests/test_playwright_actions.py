"""Focused tests for Phase 3.3 Playwright Browser Workflow Actions."""

from pathlib import Path
import threading
import time
import uuid
import pytest
from app.execution import (
    BrowserAction,
    BrowserStepSpec,
    BrowserType,
    EngineExecutionFailedError,
    EngineTaskSpec,
    EngineType,
    ExecutionManager,
    ExecutionRequest,
    ExecutionStatus,
    InvalidExecutionConfigError,
    LocatorStrategy,
    PlaywrightExecutionEngine,
    StepStatus,
    register_playwright_engine,
)
from app.execution.playwright_worker import _validate_and_resolve_navigation_url

HARNESS_PATH = Path(__file__).resolve().with_name("playwright_test_harness.py")


def _chromium_available() -> bool:
    return PlaywrightExecutionEngine().health_check(BrowserType.CHROMIUM).available


def _metric_map(result) -> dict[str, float]:
    return {m.metric_name: m.metric_value for m in result.metrics}


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_real_chromium_all_seven_actions_and_locator_strategies(caplog):
    """Execute navigate, fill, select, check, uncheck, click, wait_for_element across all 7 locator strategies."""
    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH)
    secret_email = "secret-user@example.com"

    # Intentionally include unsorted step_order to verify ascending order execution
    steps = [
        BrowserStepSpec(
            step_id="step-wait-banner",
            step_order=9,
            action=BrowserAction.WAIT_FOR_ELEMENT,
            locator_strategy=LocatorStrategy.TEST_ID,
            locator_value="status-banner",
            timeout_ms=3000,
        ),
        BrowserStepSpec(
            step_id="step-click-role",
            step_order=8,
            action=BrowserAction.CLICK,
            locator_strategy=LocatorStrategy.ROLE,
            locator_value="button[name='Save Preferences']",
        ),
        BrowserStepSpec(
            step_id="step-wait-hint-text",
            step_order=7,
            action=BrowserAction.WAIT_FOR_ELEMENT,
            locator_strategy=LocatorStrategy.TEXT,
            locator_value="Interactive Offline Mode",
        ),
        BrowserStepSpec(
            step_id="step-uncheck-news",
            step_order=6,
            action=BrowserAction.UNCHECK,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#subscribe-news",
        ),
        BrowserStepSpec(
            step_id="step-check-terms",
            step_order=5,
            action=BrowserAction.CHECK,
            locator_strategy=LocatorStrategy.LABEL,
            locator_value="Accept Terms",
        ),
        BrowserStepSpec(
            step_id="step-select-role",
            step_order=4,
            action=BrowserAction.SELECT,
            locator_strategy=LocatorStrategy.XPATH,
            locator_value="//select[@id='role-select']",
            input_value="admin",
        ),
        BrowserStepSpec(
            step_id="step-fill-placeholder",
            step_order=3,
            action=BrowserAction.FILL,
            locator_strategy=LocatorStrategy.PLACEHOLDER,
            locator_value="Enter your email",
            input_value=secret_email,
        ),
        BrowserStepSpec(
            step_id="step-wait-shell",
            step_order=2,
            action=BrowserAction.WAIT_FOR_ELEMENT,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="[data-testid='app-shell']",
        ),
        BrowserStepSpec(
            step_id="step-nav",
            step_order=1,
            action=BrowserAction.NAVIGATE,
            url="/workspace",
        ),
    ]

    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        persona_name="AdminUser",
        virtual_users=1,
        steps=steps,
    )

    manager = ExecutionManager()
    register_playwright_engine(manager, engine)

    req = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        configuration_snapshot={
            "virtual_users": 1,
            "browser_type": "chromium",
            "headless": True,
            "failure_policy": "stop_on_failure",
        },
        tasks=[task],
    )

    agg = manager.execute(req)
    assert agg.overall_status == ExecutionStatus.COMPLETED
    assert agg.total_checks == 9
    assert agg.passed_checks == 9
    assert agg.failed_checks == 0

    res = agg.engine_results[EngineType.PLAYWRIGHT]
    assert res.status == ExecutionStatus.COMPLETED
    assert [o.step_order for o in res.step_outcomes] == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert [o.step_id for o in res.step_outcomes] == [
        "step-nav",
        "step-wait-shell",
        "step-fill-placeholder",
        "step-select-role",
        "step-check-terms",
        "step-uncheck-news",
        "step-wait-hint-text",
        "step-click-role",
        "step-wait-banner",
    ]
    for outcome in res.step_outcomes:
        assert outcome.status == StepStatus.PASSED
        assert outcome.started_at is not None
        assert outcome.completed_at is not None
        assert outcome.completed_at >= outcome.started_at
        assert outcome.latency_ms is not None and outcome.latency_ms >= 0.0

    assert res.metadata["total_steps"] == 9
    assert res.metadata["successful_steps"] == 9
    assert res.metadata["failed_steps"] == 0
    assert res.metadata["skipped_steps"] == 0
    assert res.metadata["browser_type"] == "chromium"
    assert res.metadata["allocated_contexts"] == 1
    assert res.metadata["worker_status"] == "completed"
    assert res.metadata["execution_duration_ms"] > 0.0
    assert res.metadata["contexts_closed"] == 1
    assert res.metadata["pages_closed"] == 1
    assert res.metadata["browser_closed"] is True

    metrics = _metric_map(res)
    assert metrics["browser_steps_total"] == 9.0
    assert metrics["browser_steps_passed"] == 9.0
    assert metrics["browser_steps_failed"] == 0.0
    assert metrics["browser_steps_skipped"] == 0.0

    # Secret input value must never leak into logs or returned results
    assert secret_email not in str(agg.model_dump())
    assert secret_email not in caplog.text


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_stop_on_failure_policy_and_cleanup():
    """Default stop_on_failure halts after step failure, marks remaining steps SKIPPED, and cleans up."""
    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH)
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        persona_name="StopFlow",
        virtual_users=1,
        steps=[
            BrowserStepSpec(step_id="s1", step_order=1, action=BrowserAction.NAVIGATE, url="/workspace"),
            BrowserStepSpec(
                step_id="s2",
                step_order=2,
                action=BrowserAction.CLICK,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#does-not-exist",
                timeout_ms=250,
            ),
            BrowserStepSpec(
                step_id="s3",
                step_order=3,
                action=BrowserAction.CLICK,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#submit-btn",
            ),
        ],
    )

    res = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[task],
        configuration_snapshot={"browser_type": "chromium", "failure_policy": "stop_on_failure"},
    )

    assert res.status == ExecutionStatus.PARTIAL
    assert [(o.step_id, o.status) for o in res.step_outcomes] == [
        ("s1", StepStatus.PASSED),
        ("s2", StepStatus.FAILED),
        ("s3", StepStatus.SKIPPED),
    ]
    assert "timeout" in (res.step_outcomes[1].error_message or "").lower()
    assert res.metadata["total_steps"] == 3
    assert res.metadata["successful_steps"] == 1
    assert res.metadata["failed_steps"] == 1
    assert res.metadata["skipped_steps"] == 1
    assert res.metadata["contexts_closed"] == 1
    assert res.metadata["pages_closed"] == 1
    assert res.metadata["browser_closed"] is True
    assert res.metadata["playwright_stopped"] is True
    assert engine.active_run_ids() == []


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_continue_on_failure_policy_and_step_timeout_handling():
    """continue_on_failure records step timeout failure and proceeds to execute remaining steps."""
    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH)
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        persona_name="ContinueFlow",
        virtual_users=1,
        steps=[
            BrowserStepSpec(step_id="s1", step_order=1, action=BrowserAction.NAVIGATE, url="/workspace"),
            BrowserStepSpec(
                step_id="s2",
                step_order=2,
                action=BrowserAction.WAIT_FOR_ELEMENT,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#never-appears",
                timeout_ms=250,
            ),
            BrowserStepSpec(
                step_id="s3",
                step_order=3,
                action=BrowserAction.CLICK,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#submit-btn",
            ),
        ],
    )

    res = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[task],
        configuration_snapshot={"browser_type": "chromium", "failure_policy": "continue_on_failure"},
    )

    assert res.status == ExecutionStatus.PARTIAL
    assert [(o.step_id, o.status) for o in res.step_outcomes] == [
        ("s1", StepStatus.PASSED),
        ("s2", StepStatus.FAILED),
        ("s3", StepStatus.PASSED),
    ]
    assert res.metadata["failure_policy"] == "continue_on_failure"
    assert res.metadata["total_steps"] == 3
    assert res.metadata["successful_steps"] == 2
    assert res.metadata["failed_steps"] == 1
    assert res.metadata["skipped_steps"] == 0
    assert res.metadata["contexts_closed"] == 1
    assert res.metadata["browser_closed"] is True


def test_invalid_navigation_url_and_failure_policy_rejected():
    """Verify invalid failure_policy, SSRF URLs, and cross-origin navigation fail at both parent & worker levels."""
    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH)
    valid_task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=1,
        steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/ok")],
    )

    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration(
            "https://authorized-app.example.com",
            [valid_task],
            {"failure_policy": "ignore_and_crash"},
        )

    cross_origin = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=1,
        steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="https://evil.example.org/login")],
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [cross_origin], {})

    # Worker defense-in-depth URL validator also rejects private, cross-origin, and dangerous URLs
    with pytest.raises(ValueError):
        _validate_and_resolve_navigation_url("https://evil.example.org/p", "https://authorized-app.example.com")
    with pytest.raises(ValueError):
        _validate_and_resolve_navigation_url("javascript:alert(1)", "https://authorized-app.example.com")
    with pytest.raises(Exception):
        _validate_and_resolve_navigation_url("http://127.0.0.1/admin", "http://127.0.0.1")


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_cancellation_during_workflow_execution_and_cleanup(monkeypatch, tmp_path: Path):
    """Cancelling an active workflow halts subsequent steps, returns CANCELLED, and closes resources."""
    signal_file = tmp_path / "step1_done.flag"
    monkeypatch.setenv("TESTPILOT_PW_STEP1_SIGNAL_FILE", str(signal_file))

    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH, grace_period_seconds=8.0)
    run_id = uuid.uuid4()

    steps = [BrowserStepSpec(step_id="fast-1", step_order=1, action=BrowserAction.NAVIGATE, url="/workspace")]
    steps.extend(
        BrowserStepSpec(step_id=f"slow-{i}", step_order=i, action=BrowserAction.NAVIGATE, url="/slow")
        for i in range(2, 20)
    )
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        persona_name="SlowRunner",
        virtual_users=1,
        steps=steps,
    )

    finished = threading.Event()
    cancelled_flag = {"ok": False}

    def _cancel_mid_workflow():
        while not finished.is_set():
            if run_id in engine.active_run_ids() and signal_file.is_file():
                # Give step 1 a brief moment to record PASSED before stopping remaining /slow steps
                time.sleep(0.3)
                if not finished.is_set():
                    cancelled_flag["ok"] = engine.cancel(run_id)
                return
            time.sleep(0.05)

    t = threading.Thread(target=_cancel_mid_workflow, daemon=True)
    t.start()
    try:
        res = engine.execute(
            test_run_id=run_id,
            target_base_url="https://authorized-app.example.com",
            tasks=[task],
            configuration_snapshot={"browser_type": "chromium", "headless": True},
        )
    finally:
        finished.set()
        t.join(timeout=5.0)

    assert cancelled_flag["ok"] is True
    assert res.status == ExecutionStatus.CANCELLED
    assert res.metadata["worker_status"] == "cancelled"
    assert res.metadata["contexts_created"] == 1
    assert res.metadata["contexts_closed"] == 1
    assert res.metadata["pages_closed"] == 1
    assert res.metadata["browser_closed"] is True
    assert res.metadata["successful_steps"] >= 1
    assert res.metadata["skipped_steps"] >= 1
    assert engine.active_run_ids() == []


def test_worker_crash_distinguished_from_normal_step_failure(tmp_path: Path):
    """Abrupt worker crash raises PLAYWRIGHT_WORKER_CRASHED rather than mimicking a failed step outcome."""
    crash_worker = tmp_path / "crash_pw.py"
    crash_worker.write_text("import os\nos._exit(139)\n", encoding="utf-8")

    engine = PlaywrightExecutionEngine(
        worker_entrypoint=crash_worker,
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=1,
        steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/login")],
    )

    with pytest.raises(EngineExecutionFailedError) as exc_info:
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[task],
            configuration_snapshot={"browser_type": "chromium"},
        )
    assert exc_info.value.error_code == "PLAYWRIGHT_WORKER_CRASHED"
