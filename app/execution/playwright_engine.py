"""Playwright browser execution engine foundation (Phase 3.1).

Provides the ExecutionEngine adapter, strict browser configuration & workflow validation,
origin-restricted navigation checks, dependency health checks without eager Playwright
imports, and ExecutionManager registration. Actual browser launching/execution is
deferred to Phase 3.2.
"""

import importlib.metadata
import importlib.util
from typing import Any, Dict, List, Optional, Set, Union
from urllib.parse import urlparse
import uuid
from pydantic import BaseModel, Field, ValidationError
from app.core.exceptions import SSRFBlockedError
from app.core.logging import get_logger
from app.core.security import validate_target_url
from app.execution.base import ExecutionEngine
from app.execution.contracts import (
    BrowserAction,
    BrowserStepSpec,
    BrowserType,
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    WorkflowStepSpec,
)
from app.execution.exceptions import (
    EngineExecutionFailedError,
    EngineUnavailableError,
    InvalidExecutionConfigError,
)
from app.execution.manager import ExecutionManager

logger = get_logger("playwright_engine")

ALLOWED_BROWSER_TYPES: Set[BrowserType] = {
    BrowserType.CHROMIUM,
    BrowserType.FIREFOX,
    BrowserType.WEBKIT,
}
MIN_NAVIGATION_TIMEOUT_MS = 1000
MAX_NAVIGATION_TIMEOUT_MS = 120000
DEFAULT_NAVIGATION_TIMEOUT_MS = 30000
MIN_ACTION_TIMEOUT_MS = 500
MAX_ACTION_TIMEOUT_MS = 60000
DEFAULT_ACTION_TIMEOUT_MS = 10000
MAX_BROWSER_CONTEXTS = 20
MAX_WORKFLOW_STEPS = 100

_FORBIDDEN_STEP_PAYLOAD_KEYS: Set[str] = {
    "code",
    "script",
    "js",
    "javascript",
    "python",
    "python_code",
    "eval",
    "exec",
    "function",
    "fn",
}


class PlaywrightRunPlan(BaseModel):
    """Validated, declarative Playwright execution plan without sensitive input data."""

    target_base_url: str
    browser_type: BrowserType = BrowserType.CHROMIUM
    headless: bool = True
    navigation_timeout_ms: int = Field(
        default=DEFAULT_NAVIGATION_TIMEOUT_MS,
        ge=MIN_NAVIGATION_TIMEOUT_MS,
        le=MAX_NAVIGATION_TIMEOUT_MS,
    )
    action_timeout_ms: int = Field(
        default=DEFAULT_ACTION_TIMEOUT_MS,
        ge=MIN_ACTION_TIMEOUT_MS,
        le=MAX_ACTION_TIMEOUT_MS,
    )
    max_browser_contexts: int = Field(default=MAX_BROWSER_CONTEXTS, ge=1, le=MAX_BROWSER_CONTEXTS)
    allocated_contexts: int = Field(ge=1, le=MAX_BROWSER_CONTEXTS)
    isolate_contexts_per_run: bool = True
    tasks_count: int = Field(ge=1)
    total_steps_count: int = Field(ge=1)


class PlaywrightExecutionEngine(ExecutionEngine):
    """
    ExecutionEngine foundation adapter for Playwright-based browser workflows.

    Never imports `playwright` eagerly during module import or health checks, so the
    rest of TestPilot AI starts cleanly even if Playwright is absent.
    """

    def __init__(self, playwright_module_name: str = "playwright") -> None:
        self._playwright_module_name = playwright_module_name

    @property
    def engine_type(self) -> EngineType:
        return EngineType.PLAYWRIGHT

    @property
    def engine_name(self) -> str:
        return "Playwright Browser Execution Engine"

    def _detect_playwright_version(self) -> Optional[str]:
        spec = importlib.util.find_spec(self._playwright_module_name)
        if spec is None:
            return None
        try:
            return importlib.metadata.version(self._playwright_module_name)
        except importlib.metadata.PackageNotFoundError:
            return "installed"

    def health_check(self) -> EngineHealthStatus:
        """Check Playwright package availability without importing Playwright or launching browsers."""
        version = self._detect_playwright_version()
        if version is None:
            return EngineHealthStatus(
                engine_type=self.engine_type,
                engine_name=self.engine_name,
                available=False,
                version=None,
                details={"reason": f"Python package '{self._playwright_module_name}' is not installed."},
            )
        return EngineHealthStatus(
            engine_type=self.engine_type,
            engine_name=self.engine_name,
            available=True,
            version=version,
            details={
                "module": self._playwright_module_name,
                "supported_browsers": sorted(b.value for b in ALLOWED_BROWSER_TYPES),
                "execution_implemented": False,
            },
        )

    def _validate_target_base_url(self, target_base_url: str) -> str:
        try:
            return validate_target_url(target_base_url, resolve_dns=True)
        except SSRFBlockedError as exc:
            raise InvalidExecutionConfigError(
                f"Target URL blocked by SSRF security policy: {exc.message}",
                engine_type=self.engine_type.value,
            ) from exc

    def _validate_navigation_url(self, step: BrowserStepSpec, base_url: str) -> None:
        raw_url = (step.url or "").strip()
        if not raw_url:
            raise InvalidExecutionConfigError(
                f"Step {step.step_order} ('navigate') requires a non-empty URL or path.",
                engine_type=self.engine_type.value,
            )

        if raw_url.startswith("//"):
            raise InvalidExecutionConfigError(
                f"Step {step.step_order} protocol-relative URL is not allowed.",
                engine_type=self.engine_type.value,
            )

        parsed_nav = urlparse(raw_url)
        if parsed_nav.scheme or parsed_nav.netloc:
            try:
                validate_target_url(raw_url, resolve_dns=True)
            except SSRFBlockedError as exc:
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} navigation URL disallowed by SSRF policy: {exc.message}",
                    engine_type=self.engine_type.value,
                ) from exc

            parsed_base = urlparse(base_url)
            if (
                parsed_nav.scheme.lower() != parsed_base.scheme.lower()
                or parsed_nav.netloc.lower() != parsed_base.netloc.lower()
            ):
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} cross-origin navigation is unauthorized; target must match target_base_url origin.",
                    engine_type=self.engine_type.value,
                )
        elif not raw_url.startswith("/"):
            raise InvalidExecutionConfigError(
                f"Step {step.step_order} relative navigation path must start with '/'.",
                engine_type=self.engine_type.value,
            )

    def _coerce_browser_step(
        self,
        raw_step: Union[BrowserStepSpec, WorkflowStepSpec],
        task_id: str,
    ) -> BrowserStepSpec:
        if isinstance(raw_step, BrowserStepSpec):
            return raw_step

        payload = raw_step.payload or {}
        if not isinstance(payload, dict):
            raise InvalidExecutionConfigError(
                f"Step {raw_step.step_order} in task '{task_id}' payload must be a mapping.",
                engine_type=self.engine_type.value,
            )

        forbidden_found = _FORBIDDEN_STEP_PAYLOAD_KEYS.intersection({str(k).lower() for k in payload.keys()})
        if forbidden_found:
            raise InvalidExecutionConfigError(
                f"Step {raw_step.step_order} in task '{task_id}' contains forbidden script execution fields.",
                engine_type=self.engine_type.value,
            )

        action_str = (raw_step.action or "").strip().lower()
        try:
            action = BrowserAction(action_str)
        except ValueError as exc:
            raise InvalidExecutionConfigError(
                f"Step {raw_step.step_order} in task '{task_id}' uses unsupported browser action '{raw_step.action}'.",
                engine_type=self.engine_type.value,
            ) from exc

        candidate: Dict[str, Any] = {
            "step_id": payload.get("step_id") or f"{task_id}-step-{raw_step.step_order}",
            "step_order": raw_step.step_order,
            "action": action,
            "url": raw_step.target if raw_step.target is not None else payload.get("url"),
            "locator_strategy": payload.get("locator_strategy"),
            "locator_value": payload.get("locator_value"),
            "input_value": payload.get("input_value"),
            "expected_value": payload.get("expected_value"),
            "timeout_ms": raw_step.timeout_ms,
            "screenshot": payload.get("screenshot"),
        }

        try:
            return BrowserStepSpec.model_validate(candidate)
        except ValidationError as exc:
            first_msg = exc.errors()[0].get("msg", "Invalid browser step definition.") if exc.errors() else "Invalid browser step definition."
            raise InvalidExecutionConfigError(
                f"Step {raw_step.step_order} ('{action.value}') in task '{task_id}' is invalid: {first_msg}",
                engine_type=self.engine_type.value,
            ) from exc

    def _validate_task(self, task: EngineTaskSpec, base_url: str) -> List[BrowserStepSpec]:
        if task.engine_type != EngineType.PLAYWRIGHT:
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' has engine_type '{task.engine_type.value}', expected 'playwright'.",
                engine_type=self.engine_type.value,
            )

        if not isinstance(task.virtual_users, int) or isinstance(task.virtual_users, bool) or not (1 <= task.virtual_users <= MAX_BROWSER_CONTEXTS):
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' virtual_users (browser contexts) must be between 1 and {MAX_BROWSER_CONTEXTS}.",
                engine_type=self.engine_type.value,
            )

        if not task.steps:
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' must define at least one browser workflow step.",
                engine_type=self.engine_type.value,
            )

        if len(task.steps) > MAX_WORKFLOW_STEPS:
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' exceeds maximum allowed workflow step count ({MAX_WORKFLOW_STEPS}).",
                engine_type=self.engine_type.value,
            )

        validated_steps: List[BrowserStepSpec] = []
        seen_orders: Set[int] = set()

        for raw_step in task.steps:
            step = self._coerce_browser_step(raw_step, task.task_id)
            if step.step_order in seen_orders:
                raise InvalidExecutionConfigError(
                    f"Task '{task.task_id}' contains duplicate step_order {step.step_order}.",
                    engine_type=self.engine_type.value,
                )
            seen_orders.add(step.step_order)

            if step.timeout_ms is not None and step.timeout_ms > MAX_NAVIGATION_TIMEOUT_MS:
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} timeout_ms cannot exceed {MAX_NAVIGATION_TIMEOUT_MS}ms.",
                    engine_type=self.engine_type.value,
                )

            if step.action == BrowserAction.NAVIGATE:
                self._validate_navigation_url(step, base_url)
            elif step.url is not None:
                self._validate_navigation_url(step, base_url)

            validated_steps.append(step)

        return validated_steps

    def build_validated_plan(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> PlaywrightRunPlan:
        """Validate browser configuration, step contracts, and SSRF/origin safety into a run plan."""
        safe_url = self._validate_target_base_url(target_base_url)

        if not tasks:
            raise InvalidExecutionConfigError(
                "Playwright engine requires at least one assigned EngineTaskSpec.",
                engine_type=self.engine_type.value,
            )

        snap = configuration_snapshot or {}

        raw_browser_type = snap.get("browser_type", BrowserType.CHROMIUM.value)
        if not isinstance(raw_browser_type, (str, BrowserType)):
            raise InvalidExecutionConfigError(
                "configuration_snapshot.browser_type must be a supported browser name ('chromium', 'firefox', 'webkit').",
                engine_type=self.engine_type.value,
            )
        normalized_browser = raw_browser_type.value if isinstance(raw_browser_type, BrowserType) else raw_browser_type.strip().lower()
        try:
            browser_type = BrowserType(normalized_browser)
        except ValueError as exc:
            raise InvalidExecutionConfigError(
                f"Unsupported Playwright browser_type '{raw_browser_type}'. Allowed: chromium, firefox, webkit.",
                engine_type=self.engine_type.value,
            ) from exc

        headless = snap.get("headless", True)
        if not isinstance(headless, bool):
            raise InvalidExecutionConfigError(
                "configuration_snapshot.headless must be a boolean.",
                engine_type=self.engine_type.value,
            )

        nav_timeout = snap.get("navigation_timeout_ms", DEFAULT_NAVIGATION_TIMEOUT_MS)
        if not isinstance(nav_timeout, int) or isinstance(nav_timeout, bool) or not (
            MIN_NAVIGATION_TIMEOUT_MS <= nav_timeout <= MAX_NAVIGATION_TIMEOUT_MS
        ):
            raise InvalidExecutionConfigError(
                f"configuration_snapshot.navigation_timeout_ms must be an integer between {MIN_NAVIGATION_TIMEOUT_MS} and {MAX_NAVIGATION_TIMEOUT_MS}.",
                engine_type=self.engine_type.value,
            )

        action_timeout = snap.get("action_timeout_ms", DEFAULT_ACTION_TIMEOUT_MS)
        if not isinstance(action_timeout, int) or isinstance(action_timeout, bool) or not (
            MIN_ACTION_TIMEOUT_MS <= action_timeout <= MAX_ACTION_TIMEOUT_MS
        ):
            raise InvalidExecutionConfigError(
                f"configuration_snapshot.action_timeout_ms must be an integer between {MIN_ACTION_TIMEOUT_MS} and {MAX_ACTION_TIMEOUT_MS}.",
                engine_type=self.engine_type.value,
            )

        isolate_contexts = snap.get("isolate_contexts_per_run", True)
        if not isinstance(isolate_contexts, bool) or not isolate_contexts:
            raise InvalidExecutionConfigError(
                "Browser contexts must remain isolated between independent test runs (isolate_contexts_per_run=True).",
                engine_type=self.engine_type.value,
            )

        max_contexts = snap.get("max_browser_contexts", MAX_BROWSER_CONTEXTS)
        if not isinstance(max_contexts, int) or isinstance(max_contexts, bool) or not (1 <= max_contexts <= MAX_BROWSER_CONTEXTS):
            raise InvalidExecutionConfigError(
                f"configuration_snapshot.max_browser_contexts must be an integer between 1 and {MAX_BROWSER_CONTEXTS}.",
                engine_type=self.engine_type.value,
            )

        total_steps = 0
        for task in tasks:
            validated_steps = self._validate_task(task, safe_url)
            total_steps += len(validated_steps)

        allocated_contexts = sum(t.virtual_users for t in tasks)
        if allocated_contexts > max_contexts:
            raise InvalidExecutionConfigError(
                f"Requested Playwright contexts ({allocated_contexts}) exceeds max_browser_contexts ({max_contexts}).",
                engine_type=self.engine_type.value,
            )

        if "virtual_users" in snap:
            snap_vus = snap["virtual_users"]
            if not isinstance(snap_vus, int) or isinstance(snap_vus, bool) or not (1 <= snap_vus <= 500):
                raise InvalidExecutionConfigError(
                    "configuration_snapshot.virtual_users must be an integer between 1 and 500.",
                    engine_type=self.engine_type.value,
                )
            if allocated_contexts > snap_vus:
                raise InvalidExecutionConfigError(
                    f"Requested Playwright contexts ({allocated_contexts}) exceeds configured virtual_users ({snap_vus}).",
                    engine_type=self.engine_type.value,
                )

        return PlaywrightRunPlan(
            target_base_url=safe_url,
            browser_type=browser_type,
            headless=headless,
            navigation_timeout_ms=nav_timeout,
            action_timeout_ms=action_timeout,
            max_browser_contexts=max_contexts,
            allocated_contexts=allocated_contexts,
            isolate_contexts_per_run=True,
            tasks_count=len(tasks),
            total_steps_count=total_steps,
        )

    def validate_configuration(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> None:
        """Validate Playwright configuration and declarative browser workflows prior to execution."""
        plan = self.build_validated_plan(target_base_url, tasks, configuration_snapshot)
        logger.info(
            "playwright_configuration_validated",
            browser_type=plan.browser_type.value,
            headless=plan.headless,
            allocated_contexts=plan.allocated_contexts,
            max_browser_contexts=plan.max_browser_contexts,
            tasks_count=plan.tasks_count,
            total_steps_count=plan.total_steps_count,
        )

    def execute(
        self,
        test_run_id: uuid.UUID,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> EngineExecutionResult:
        """
        Validate dependencies and browser configuration, then signal unimplemented runtime.

        Actual Playwright browser launching and execution will be implemented in Phase 3.2.
        """
        health = self.health_check()
        if not health.available:
            raise EngineUnavailableError(
                health.details.get("reason", "Playwright dependency is not available."),
                engine_type=self.engine_type.value,
            )

        self.build_validated_plan(target_base_url, tasks, configuration_snapshot)
        raise EngineExecutionFailedError(
            "Playwright browser execution runtime is not implemented yet (Phase 3.1 foundation).",
            engine_type=self.engine_type.value,
            error_code="PLAYWRIGHT_EXECUTION_NOT_IMPLEMENTED",
        )


def register_playwright_engine(
    manager: ExecutionManager,
    engine: Optional[PlaywrightExecutionEngine] = None,
) -> PlaywrightExecutionEngine:
    """Register a PlaywrightExecutionEngine with ExecutionManager without launching any browser."""
    adapter = engine or PlaywrightExecutionEngine()
    manager.register_engine(adapter)
    return adapter
