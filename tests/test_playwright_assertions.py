"""Focused tests for Phase 3.4 Playwright Browser Assertions (assert_visible & assert_text)."""

from pathlib import Path
import uuid
import pytest
from pydantic import ValidationError
from app.execution import (
    BrowserAction,
    BrowserStepSpec,
    BrowserType,
    EngineTaskSpec,
    EngineType,
    ExecutionManager,
    ExecutionRequest,
    ExecutionStatus,
    InvalidExecutionConfigError,
    LocatorStrategy,
    PlaywrightExecutionEngine,
    StepStatus,
    TextMatchMode,
    WorkflowStepSpec,
    register_playwright_engine,
)

HARNESS_PATH = Path(__file__).resolve().with_name("playwright_test_harness.py")


def _chromium_available() -> bool:
    return PlaywrightExecutionEngine().health_check(BrowserType.CHROMIUM).available


# ---------------------------------------------------------------------------
# Contract validation tests (no browser required)
# ---------------------------------------------------------------------------


def test_assert_text_contract_validation_and_irrelevant_fields_rejected():
    """Validate assert_text expected_value, match_mode, and rejection of cross-action irrelevant fields."""
    # Missing expected_value rejected for assert_text
    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.ASSERT_TEXT,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#page-title",
            match_mode=TextMatchMode.EXACT,
        )

    # Blank expected_value rejected
    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.ASSERT_TEXT,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#page-title",
            expected_value="   ",
            match_mode=TextMatchMode.PARTIAL,
        )

    # Invalid match_mode rejected
    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.ASSERT_TEXT,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#page-title",
            expected_value="Offline Workspace",
            match_mode="regex_eval",
        )

    # Irrelevant fields must not silently pass validation
    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.CLICK,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#submit-btn",
            match_mode=TextMatchMode.EXACT,
        )
    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.ASSERT_VISIBLE,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#page-title",
            expected_value="Offline Workspace",
        )
    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.CLICK,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#submit-btn",
            input_value="unexpected",
        )
    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.NAVIGATE,
            url="/workspace",
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#submit-btn",
        )
    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.SCREENSHOT,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#submit-btn",
        )

    # Coerced WorkflowStepSpec invalid match_mode rejected by PlaywrightExecutionEngine
    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH)
    bad_coerced = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        steps=[
            WorkflowStepSpec(
                step_order=1,
                action="assert_text",
                payload={
                    "locator_strategy": "css",
                    "locator_value": "#page-title",
                    "expected_value": "Offline Workspace",
                    "match_mode": "fuzzy_bogus",
                },
            )
        ],
    )
    from app.execution.playwright_worker import _execute_browser_step

    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration("https://authorized-app.example.com", [bad_coerced], {})

    # Verify post-navigation redirect detection blocks off-origin or SSRF final URLs
    class _RedirectingPage:
        def __init__(self, final_url: str) -> None:
            self.final_url = final_url
            self.url = "about:blank"

        def goto(self, _url: str, **_kw) -> None:
            self.url = self.final_url

    with pytest.raises(ValueError):
        _execute_browser_step(
            page=_RedirectingPage("https://evil.other.com/landing"),
            step={"action": "navigate", "url": "/sso"},
            target_base_url="https://authorized-app.example.com",
            nav_timeout_ms=5000,
            action_timeout_ms=5000,
        )
    with pytest.raises(Exception):
        _execute_browser_step(
            page=_RedirectingPage("http://127.0.0.1:8080/internal"),
            step={"action": "navigate", "url": "/sso"},
            target_base_url="https://authorized-app.example.com",
            nav_timeout_ms=5000,
            action_timeout_ms=5000,
        )


# ---------------------------------------------------------------------------
# Live offline Chromium assertion tests
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_assert_visible_passes_for_visible_and_fails_for_hidden_and_missing():
    """Verify assert_visible passes when visible and fails on hidden or missing elements within timeout."""
    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH)
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        persona_name="VisChecker",
        virtual_users=1,
        steps=[
            BrowserStepSpec(step_id="vis-nav", step_order=1, action=BrowserAction.NAVIGATE, url="/workspace"),
            BrowserStepSpec(
                step_id="vis-ok",
                step_order=2,
                action=BrowserAction.ASSERT_VISIBLE,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#page-title",
                timeout_ms=2000,
            ),
            BrowserStepSpec(
                step_id="vis-hidden",
                step_order=3,
                action=BrowserAction.ASSERT_VISIBLE,
                locator_strategy=LocatorStrategy.TEST_ID,
                locator_value="hidden-secret-panel",
                timeout_ms=250,
            ),
            BrowserStepSpec(
                step_id="vis-missing",
                step_order=4,
                action=BrowserAction.ASSERT_VISIBLE,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#nonexistent-widget",
                timeout_ms=250,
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
        ("vis-nav", StepStatus.PASSED),
        ("vis-ok", StepStatus.PASSED),
        ("vis-hidden", StepStatus.FAILED),
        ("vis-missing", StepStatus.FAILED),
    ]
    assert "not visible within 250ms" in (res.step_outcomes[2].error_message or "")
    assert "not visible within 250ms" in (res.step_outcomes[3].error_message or "")
    assert res.step_outcomes[2].latency_ms is not None and res.step_outcomes[2].latency_ms >= 200.0
    assert res.metadata["worker_status"] == "partial"
    assert res.metadata["browser_closed"] is True


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_assert_text_exact_and_partial_matching_pass_and_fail_without_leaking_secrets(caplog):
    """Verify exact/partial text assertions plus strict redaction of page HTML and secrets."""
    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH)
    secret_input = "MyPass!4321"
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        persona_name="TextChecker",
        virtual_users=1,
        steps=[
            BrowserStepSpec(step_id="t-nav", step_order=1, action=BrowserAction.NAVIGATE, url="/workspace"),
            BrowserStepSpec(
                step_id="t-fill-secret",
                step_order=2,
                action=BrowserAction.FILL,
                locator_strategy=LocatorStrategy.LABEL,
                locator_value="Work Email",
                input_value=secret_input,
            ),
            BrowserStepSpec(
                step_id="t-exact-pass",
                step_order=3,
                action=BrowserAction.ASSERT_TEXT,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#page-title",
                expected_value="Offline Workspace",
                match_mode=TextMatchMode.EXACT,
            ),
            BrowserStepSpec(
                step_id="t-partial-pass",
                step_order=4,
                action=BrowserAction.ASSERT_TEXT,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="p.hint-text",
                expected_value="Offline Mode",
                match_mode=TextMatchMode.PARTIAL,
            ),
            BrowserStepSpec(
                step_id="t-exact-fail",
                step_order=5,
                action=BrowserAction.ASSERT_TEXT,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#page-title",
                expected_value="Offline",
                match_mode=TextMatchMode.EXACT,
                timeout_ms=250,
            ),
            BrowserStepSpec(
                step_id="t-partial-fail-sensitive",
                step_order=6,
                action=BrowserAction.ASSERT_TEXT,
                locator_strategy=LocatorStrategy.TEST_ID,
                locator_value="sensitive-box",
                expected_value="Expected Public Label",
                match_mode=TextMatchMode.PARTIAL,
                timeout_ms=250,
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
        ("t-nav", StepStatus.PASSED),
        ("t-fill-secret", StepStatus.PASSED),
        ("t-exact-pass", StepStatus.PASSED),
        ("t-partial-pass", StepStatus.PASSED),
        ("t-exact-fail", StepStatus.FAILED),
        ("t-partial-fail-sensitive", StepStatus.FAILED),
    ]

    exact_fail_err = res.step_outcomes[4].error_message or ""
    assert "match_mode=exact" in exact_fail_err
    assert "Offline" in exact_fail_err

    sensitive_fail_err = res.step_outcomes[5].error_message or ""
    assert "match_mode=partial" in sensitive_fail_err
    assert "Expected Public Label" in sensitive_fail_err
    # Must NEVER leak actual sensitive DOM text or HTML tags or user form secrets
    assert "tok_live_SuperSensitive999" not in sensitive_fail_err
    assert "<html" not in sensitive_fail_err.lower()
    assert "tok_live_SuperSensitive999" not in str(res.model_dump())
    assert secret_input not in str(res.model_dump())
    assert secret_input not in caplog.text


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_assertion_integration_stop_on_failure_and_manager_workflow():
    """Verify assertions integrate with existing actions, ExecutionManager, and stop_on_failure policy."""
    manager = ExecutionManager()
    register_playwright_engine(manager, PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH))

    # Passing mixed workflow: navigate -> interact -> click -> assert_visible -> assert_text
    passing_task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        persona_name="JourneyUser",
        virtual_users=1,
        steps=[
            BrowserStepSpec(step_id="j1", step_order=1, action=BrowserAction.NAVIGATE, url="/workspace"),
            BrowserStepSpec(
                step_id="j2",
                step_order=2,
                action=BrowserAction.CLICK,
                locator_strategy=LocatorStrategy.ROLE,
                locator_value="button[name='Save Preferences']",
            ),
            BrowserStepSpec(
                step_id="j3",
                step_order=3,
                action=BrowserAction.ASSERT_VISIBLE,
                locator_strategy=LocatorStrategy.TEST_ID,
                locator_value="status-banner",
                timeout_ms=2000,
            ),
            BrowserStepSpec(
                step_id="j4",
                step_order=4,
                action=BrowserAction.ASSERT_TEXT,
                locator_strategy=LocatorStrategy.TEST_ID,
                locator_value="status-banner",
                expected_value="Preferences Saved",
                match_mode=TextMatchMode.EXACT,
            ),
        ],
    )
    req_pass = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        configuration_snapshot={"virtual_users": 1, "browser_type": "chromium"},
        tasks=[passing_task],
    )
    agg_pass = manager.execute(req_pass)
    assert agg_pass.overall_status == ExecutionStatus.COMPLETED
    assert agg_pass.total_checks == 4
    assert agg_pass.passed_checks == 4
    assert agg_pass.failed_checks == 0

    # Stopping workflow via failed assertion under stop_on_failure
    failing_task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        persona_name="StopOnAssert",
        virtual_users=1,
        steps=[
            BrowserStepSpec(step_id="a1", step_order=1, action=BrowserAction.NAVIGATE, url="/workspace"),
            BrowserStepSpec(
                step_id="a2",
                step_order=2,
                action=BrowserAction.ASSERT_TEXT,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#page-title",
                expected_value="Wrong Header",
                match_mode=TextMatchMode.EXACT,
                timeout_ms=250,
            ),
            BrowserStepSpec(
                step_id="a3",
                step_order=3,
                action=BrowserAction.ASSERT_VISIBLE,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#page-title",
            ),
        ],
    )
    req_stop = ExecutionRequest(
        test_run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        configuration_snapshot={
            "virtual_users": 1,
            "browser_type": "chromium",
            "failure_policy": "stop_on_failure",
        },
        tasks=[failing_task],
    )
    agg_stop = manager.execute(req_stop)
    assert agg_stop.overall_status == ExecutionStatus.PARTIAL
    pw_res = agg_stop.engine_results[EngineType.PLAYWRIGHT]
    assert [(o.step_id, o.status) for o in pw_res.step_outcomes] == [
        ("a1", StepStatus.PASSED),
        ("a2", StepStatus.FAILED),
        ("a3", StepStatus.SKIPPED),
    ]
    assert pw_res.step_outcomes[1].started_at is not None
    assert pw_res.step_outcomes[1].completed_at is not None
    assert pw_res.step_outcomes[1].completed_at >= pw_res.step_outcomes[1].started_at
    assert pw_res.step_outcomes[1].expected_value == "Wrong Header"
    assert pw_res.metadata["worker_status"] == "partial"
    assert pw_res.metadata["failed_steps"] == 1
    assert pw_res.metadata["skipped_steps"] == 1
