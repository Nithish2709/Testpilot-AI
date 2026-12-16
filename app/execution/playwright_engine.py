"""Playwright browser execution engine adapter with process-isolated runtime (Phase 3.2).

The parent process validates browser configuration, workflow contracts, SSRF/origin
safety, and dependency/binary availability without importing `playwright` directly.
Execution launches `playwright_worker.py` in a dedicated OS child process via JSON IPC
and tracks active processes per `test_run_id` for bounded timeouts and cancellation.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union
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
    EvidenceRef,
    ExecutionStatus,
    MetricSample,
    StepOutcome,
    WorkflowStepSpec,
)
from app.execution.evidence_store import (
    DEFAULT_EVIDENCE_ROOT_DIR,
    DEFAULT_MAX_DOM_SNAPSHOT_BYTES,
    DEFAULT_MAX_SCREENSHOT_BYTES,
    EvidenceStorageError,
    LocalEvidenceStore,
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
DEFAULT_FAILURE_POLICY = "stop_on_failure"
ALLOWED_FAILURE_POLICIES: Set[str] = {"stop_on_failure", "continue_on_failure"}
DEFAULT_WORKER_ENTRYPOINT = Path(__file__).resolve().with_name("playwright_worker.py")
REPO_ROOT = Path(__file__).resolve().parent.parent.parent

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
    failure_policy: str = DEFAULT_FAILURE_POLICY
    execute_workflow_steps: bool = True
    tasks_count: int = Field(ge=1)
    total_steps_count: int = Field(ge=1)
    step_budget_seconds: float = Field(default=0.0, ge=0.0)
    runtime_hold_seconds: float = Field(default=0.0, ge=0.0, le=60.0)
    max_screenshot_bytes: int = Field(default=DEFAULT_MAX_SCREENSHOT_BYTES, ge=1)
    max_dom_snapshot_bytes: int = Field(default=DEFAULT_MAX_DOM_SNAPSHOT_BYTES, ge=1)


@dataclass
class _ActiveBrowserWorkerHandle:
    test_run_id: uuid.UUID
    process: subprocess.Popen
    stop_flag_path: Path
    cancel_requested: bool = False


def _resolve_playwright_browsers_dir(pkg_dir: Path) -> Path:
    env_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env_path == "0":
        return pkg_dir / "driver" / "package" / ".local-browsers"
    if env_path:
        return Path(env_path)
    if sys.platform.startswith("win"):
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(local_app) / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    xdg_cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(xdg_cache) / "ms-playwright"


def _is_browser_dir_installed(browser_dir: Path) -> bool:
    if not browser_dir.is_dir():
        return False
    if (browser_dir / "INSTALLATION_COMPLETE").is_file():
        return True
    try:
        return any(browser_dir.iterdir())
    except OSError:
        return False


def _inspect_browser_binaries_from_spec(spec: Any) -> Dict[str, bool]:
    """Inspect Playwright browser binary presence without importing Playwright."""
    availability: Dict[str, bool] = {b.value: False for b in ALLOWED_BROWSER_TYPES}
    origin = getattr(spec, "origin", None)
    if not origin:
        return availability

    pkg_dir = Path(origin).parent
    browsers_json = pkg_dir / "driver" / "package" / "browsers.json"
    if not browsers_json.is_file():
        return availability

    try:
        manifest = json.loads(browsers_json.read_text(encoding="utf-8"))
    except Exception:
        return availability

    revisions: Dict[str, str] = {}
    for entry in manifest.get("browsers") or []:
        name = str(entry.get("name") or "").strip().lower()
        rev = str(entry.get("revision") or "").strip()
        if name and rev:
            revisions[name] = rev

    browsers_dir = _resolve_playwright_browsers_dir(pkg_dir)
    for btype in ALLOWED_BROWSER_TYPES:
        name = btype.value
        rev = revisions.get(name)
        if rev and _is_browser_dir_installed(browsers_dir / f"{name}-{rev}"):
            availability[name] = True
        elif name == "chromium":
            hs_rev = revisions.get("chromium-headless-shell") or revisions.get("chromium_headless_shell")
            if hs_rev and _is_browser_dir_installed(browsers_dir / f"chromium_headless_shell-{hs_rev}"):
                availability[name] = True

    return availability


class PlaywrightExecutionEngine(ExecutionEngine):
    """
    ExecutionEngine adapter managing process-isolated Playwright browser runtimes.

    The parent process validates inputs and checks dependency/binary availability
    without importing Playwright directly, delegating browser lifecycle execution to
    `playwright_worker.py` in a separate OS process.
    """

    def __init__(
        self,
        playwright_module_name: str = "playwright",
        default_browser_type: BrowserType = BrowserType.CHROMIUM,
        worker_entrypoint: Optional[Path | str] = None,
        grace_period_seconds: float = 5.0,
        startup_timeout_seconds: float = 30.0,
        poll_interval_seconds: float = 0.05,
        browser_binary_checker: Optional[Callable[[Any], Dict[str, bool]]] = None,
        evidence_root_dir: Optional[Path | str] = None,
        max_screenshot_bytes: int = DEFAULT_MAX_SCREENSHOT_BYTES,
        max_dom_snapshot_bytes: int = DEFAULT_MAX_DOM_SNAPSHOT_BYTES,
    ) -> None:
        self._playwright_module_name = playwright_module_name
        self._default_browser_type = BrowserType(default_browser_type)
        self._worker_entrypoint = Path(worker_entrypoint) if worker_entrypoint else DEFAULT_WORKER_ENTRYPOINT
        self._grace_period_seconds = max(0.1, float(grace_period_seconds))
        self._startup_timeout_seconds = max(0.2, float(startup_timeout_seconds))
        self._poll_interval_seconds = max(0.01, float(poll_interval_seconds))
        self._browser_binary_checker = browser_binary_checker or _inspect_browser_binaries_from_spec
        self._evidence_root_dir = (
            Path(evidence_root_dir).resolve() if evidence_root_dir is not None else DEFAULT_EVIDENCE_ROOT_DIR.resolve()
        )
        self._max_screenshot_bytes = max(1, int(max_screenshot_bytes))
        self._max_dom_snapshot_bytes = max(1, int(max_dom_snapshot_bytes))
        self._lock = threading.Lock()
        self._active_workers: Dict[uuid.UUID, _ActiveBrowserWorkerHandle] = {}
        self._pre_cancelled_runs: Set[uuid.UUID] = set()

    @property
    def engine_type(self) -> EngineType:
        return EngineType.PLAYWRIGHT

    @property
    def engine_name(self) -> str:
        return "Playwright Browser Execution Engine"

    def _detect_playwright_package(self) -> tuple[Optional[Any], Optional[str]]:
        spec = importlib.util.find_spec(self._playwright_module_name)
        if spec is None:
            return None, None
        try:
            version = importlib.metadata.version(self._playwright_module_name)
        except importlib.metadata.PackageNotFoundError:
            version = "installed"
        return spec, version

    def health_check(self, browser_type: Optional[Union[BrowserType, str]] = None) -> EngineHealthStatus:
        """
        Verify Playwright package AND selected browser binary availability without importing Playwright.
        """
        target_browser = (
            browser_type.value
            if isinstance(browser_type, BrowserType)
            else str(browser_type).strip().lower()
            if browser_type is not None
            else self._default_browser_type.value
        )

        spec, version = self._detect_playwright_package()
        if spec is None:
            return EngineHealthStatus(
                engine_type=self.engine_type,
                engine_name=self.engine_name,
                available=False,
                version=None,
                details={
                    "status": "playwright_package_missing",
                    "error_code": "PLAYWRIGHT_PACKAGE_MISSING",
                    "selected_browser": target_browser,
                    "reason": f"Python package '{self._playwright_module_name}' is not installed.",
                    "install_hint": "Install Python package: pip install playwright",
                },
            )

        if not self._worker_entrypoint.is_file():
            return EngineHealthStatus(
                engine_type=self.engine_type,
                engine_name=self.engine_name,
                available=False,
                version=version,
                details={
                    "status": "worker_entrypoint_missing",
                    "error_code": "PLAYWRIGHT_WORKER_MISSING",
                    "selected_browser": target_browser,
                    "reason": "Playwright worker entrypoint is unavailable.",
                },
            )

        availability = dict(self._browser_binary_checker(spec))
        if not availability.get(target_browser, False):
            install_hint = f"Run: python -m playwright install {target_browser}"
            return EngineHealthStatus(
                engine_type=self.engine_type,
                engine_name=self.engine_name,
                available=False,
                version=version,
                details={
                    "status": "browser_binary_missing",
                    "error_code": "BROWSER_BINARY_MISSING",
                    "selected_browser": target_browser,
                    "browsers": availability,
                    "reason": f"Selected Playwright browser binary '{target_browser}' is not installed. {install_hint}",
                    "install_hint": install_hint,
                },
            )

        return EngineHealthStatus(
            engine_type=self.engine_type,
            engine_name=self.engine_name,
            available=True,
            version=version,
            details={
                "status": "available",
                "module": self._playwright_module_name,
                "selected_browser": target_browser,
                "browsers": availability,
                "supported_browsers": sorted(b.value for b in ALLOWED_BROWSER_TYPES),
                "process_isolated": True,
                "execution_implemented": True,
                "workflow_execution_implemented": True,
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
            "match_mode": payload.get("match_mode"),
            "timeout_ms": raw_step.timeout_ms,
            "screenshot": payload.get("screenshot"),
            "dom_snapshot": payload.get("dom_snapshot"),
        }

        try:
            return BrowserStepSpec.model_validate(candidate)
        except ValidationError as exc:
            first_msg = (
                exc.errors()[0].get("msg", "Invalid browser step definition.")
                if exc.errors()
                else "Invalid browser step definition."
            )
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

        if (
            not isinstance(task.virtual_users, int)
            or isinstance(task.virtual_users, bool)
            or not (1 <= task.virtual_users <= MAX_BROWSER_CONTEXTS)
        ):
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

            if step.action == BrowserAction.NAVIGATE or step.url is not None:
                self._validate_navigation_url(step, base_url)

            validated_steps.append(step)

        return sorted(validated_steps, key=lambda s: s.step_order)

    def _build_validated_plan_and_tasks(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> Tuple[PlaywrightRunPlan, List[Dict[str, Any]]]:
        """Validate browser config & tasks, returning the plan plus serialized step payloads."""
        safe_url = self._validate_target_base_url(target_base_url)

        if not tasks:
            raise InvalidExecutionConfigError(
                "Playwright engine requires at least one assigned EngineTaskSpec.",
                engine_type=self.engine_type.value,
            )

        snap = configuration_snapshot or {}

        raw_browser_type = snap.get("browser_type", self._default_browser_type.value)
        if not isinstance(raw_browser_type, (str, BrowserType)):
            raise InvalidExecutionConfigError(
                "configuration_snapshot.browser_type must be a supported browser name ('chromium', 'firefox', 'webkit').",
                engine_type=self.engine_type.value,
            )
        normalized_browser = (
            raw_browser_type.value if isinstance(raw_browser_type, BrowserType) else raw_browser_type.strip().lower()
        )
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
        if (
            not isinstance(nav_timeout, int)
            or isinstance(nav_timeout, bool)
            or not (MIN_NAVIGATION_TIMEOUT_MS <= nav_timeout <= MAX_NAVIGATION_TIMEOUT_MS)
        ):
            raise InvalidExecutionConfigError(
                f"configuration_snapshot.navigation_timeout_ms must be an integer between {MIN_NAVIGATION_TIMEOUT_MS} and {MAX_NAVIGATION_TIMEOUT_MS}.",
                engine_type=self.engine_type.value,
            )

        action_timeout = snap.get("action_timeout_ms", DEFAULT_ACTION_TIMEOUT_MS)
        if (
            not isinstance(action_timeout, int)
            or isinstance(action_timeout, bool)
            or not (MIN_ACTION_TIMEOUT_MS <= action_timeout <= MAX_ACTION_TIMEOUT_MS)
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
        if (
            not isinstance(max_contexts, int)
            or isinstance(max_contexts, bool)
            or not (1 <= max_contexts <= MAX_BROWSER_CONTEXTS)
        ):
            raise InvalidExecutionConfigError(
                f"configuration_snapshot.max_browser_contexts must be an integer between 1 and {MAX_BROWSER_CONTEXTS}.",
                engine_type=self.engine_type.value,
            )

        raw_policy = snap.get("failure_policy", DEFAULT_FAILURE_POLICY)
        if not isinstance(raw_policy, str) or raw_policy.strip().lower() not in ALLOWED_FAILURE_POLICIES:
            raise InvalidExecutionConfigError(
                "configuration_snapshot.failure_policy must be 'stop_on_failure' or 'continue_on_failure'.",
                engine_type=self.engine_type.value,
            )
        failure_policy = raw_policy.strip().lower()

        execute_workflow_steps = snap.get("execute_workflow_steps", True)
        if not isinstance(execute_workflow_steps, bool):
            raise InvalidExecutionConfigError(
                "configuration_snapshot.execute_workflow_steps must be a boolean.",
                engine_type=self.engine_type.value,
            )

        runtime_hold_seconds = snap.get("runtime_hold_seconds", 0.0)
        if (
            not isinstance(runtime_hold_seconds, (int, float))
            or isinstance(runtime_hold_seconds, bool)
            or not (0.0 <= float(runtime_hold_seconds) <= 60.0)
        ):
            raise InvalidExecutionConfigError(
                "configuration_snapshot.runtime_hold_seconds must be between 0 and 60.",
                engine_type=self.engine_type.value,
            )

        raw_ss_limit = snap.get("max_screenshot_bytes", self._max_screenshot_bytes)
        if not isinstance(raw_ss_limit, int) or isinstance(raw_ss_limit, bool) or raw_ss_limit < 1:
            raise InvalidExecutionConfigError(
                "configuration_snapshot.max_screenshot_bytes must be a positive integer.",
                engine_type=self.engine_type.value,
            )
        max_screenshot_bytes = min(int(raw_ss_limit), self._max_screenshot_bytes)

        raw_dom_limit = snap.get("max_dom_snapshot_bytes", self._max_dom_snapshot_bytes)
        if not isinstance(raw_dom_limit, int) or isinstance(raw_dom_limit, bool) or raw_dom_limit < 1:
            raise InvalidExecutionConfigError(
                "configuration_snapshot.max_dom_snapshot_bytes must be a positive integer.",
                engine_type=self.engine_type.value,
            )
        max_dom_snapshot_bytes = min(int(raw_dom_limit), self._max_dom_snapshot_bytes)

        total_steps = 0
        total_step_budget_ms = 0
        serialized_tasks: List[Dict[str, Any]] = []
        for task in tasks:
            validated_steps = self._validate_task(task, safe_url)
            total_steps += len(validated_steps)
            task_ms = sum(
                (s.timeout_ms or (nav_timeout if s.action == BrowserAction.NAVIGATE else action_timeout))
                for s in validated_steps
            )
            total_step_budget_ms += task_ms * task.virtual_users
            serialized_tasks.append(
                {
                    "task_id": task.task_id,
                    "workflow_id": str(task.workflow_id),
                    "persona_name": task.persona_name,
                    "virtual_users": task.virtual_users,
                    "steps": [s.model_dump(mode="json") for s in validated_steps],
                }
            )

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

        plan = PlaywrightRunPlan(
            target_base_url=safe_url,
            browser_type=browser_type,
            headless=headless,
            navigation_timeout_ms=nav_timeout,
            action_timeout_ms=action_timeout,
            max_browser_contexts=max_contexts,
            allocated_contexts=allocated_contexts,
            isolate_contexts_per_run=True,
            failure_policy=failure_policy,
            execute_workflow_steps=execute_workflow_steps,
            tasks_count=len(tasks),
            total_steps_count=total_steps,
            step_budget_seconds=round(total_step_budget_ms / 1000.0, 3),
            runtime_hold_seconds=float(runtime_hold_seconds),
            max_screenshot_bytes=max_screenshot_bytes,
            max_dom_snapshot_bytes=max_dom_snapshot_bytes,
        )
        return plan, serialized_tasks

    def build_validated_plan(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> PlaywrightRunPlan:
        """Validate browser configuration, step contracts, and SSRF/origin safety into a run plan."""
        plan, _ = self._build_validated_plan_and_tasks(target_base_url, tasks, configuration_snapshot)
        return plan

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

    @staticmethod
    def _signal_graceful_stop(handle: _ActiveBrowserWorkerHandle) -> None:
        handle.cancel_requested = True
        try:
            handle.stop_flag_path.write_text("stop", encoding="utf-8")
        except Exception:
            pass
        if os.name != "nt" and handle.process.poll() is None:
            try:
                handle.process.send_signal(signal.SIGTERM)
            except Exception:
                pass

    @staticmethod
    def _force_terminate_process(proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=0.5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass

    def _parse_worker_output(
        self,
        output_path: Path,
        returncode: int,
        worker_pid: int,
        was_cancelled: bool,
        forced_termination: bool,
        fallback_started_at: datetime,
        plan: PlaywrightRunPlan,
    ) -> EngineExecutionResult:
        if not output_path.is_file():
            if was_cancelled:
                completed_at = datetime.now(timezone.utc)
                return EngineExecutionResult(
                    engine_type=self.engine_type,
                    status=ExecutionStatus.CANCELLED,
                    started_at=fallback_started_at,
                    completed_at=max(fallback_started_at, completed_at),
                    error_message="Browser worker forcefully terminated after cancellation grace period."
                    if forced_termination
                    else None,
                    metadata={
                        "runtime_ready": False,
                        "workflow_execution_implemented": False,
                        "browser_type": plan.browser_type.value,
                        "headless": plan.headless,
                        "forced_termination": forced_termination,
                        "returncode": returncode,
                        "process_pid": worker_pid,
                    },
                )
            raise EngineExecutionFailedError(
                f"Playwright worker process terminated unexpectedly (exit code {returncode}) without producing results.",
                engine_type=self.engine_type.value,
                error_code="PLAYWRIGHT_WORKER_CRASHED",
            )

        try:
            payload = json.loads(output_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise EngineExecutionFailedError(
                f"Playwright worker emitted malformed JSON output: {type(exc).__name__}",
                engine_type=self.engine_type.value,
                error_code="PLAYWRIGHT_WORKER_INVALID_OUTPUT",
            ) from exc

        if not isinstance(payload, dict):
            raise EngineExecutionFailedError(
                "Playwright worker JSON output root must be an object.",
                engine_type=self.engine_type.value,
                error_code="PLAYWRIGHT_WORKER_INVALID_OUTPUT",
            )

        status_raw = payload.get("status", "failed")
        if payload.get("success") is False and status_raw == "failed" and not was_cancelled:
            err_code = str(payload.get("error_code") or "WORKER_RUNTIME_ERROR")
            err_msg = str(payload.get("error_message") or "Playwright worker reported an execution failure.")
            if err_code in {"PLAYWRIGHT_PACKAGE_MISSING", "BROWSER_BINARY_MISSING"}:
                raise EngineUnavailableError(
                    err_msg,
                    engine_type=self.engine_type.value,
                    error_code=err_code,
                )
            raise EngineExecutionFailedError(
                err_msg,
                engine_type=self.engine_type.value,
                error_code=err_code,
            )

        try:
            outcomes = [StepOutcome.model_validate(item) for item in payload.get("step_outcomes") or []]
            metrics = [MetricSample.model_validate(item) for item in payload.get("metrics") or []]
            evidence_refs = [EvidenceRef.model_validate(item) for item in payload.get("evidence") or []]
            store = LocalEvidenceStore(root_dir=self._evidence_root_dir)
            for ev in evidence_refs:
                verified_bytes = store.verify_artifact(ev.storage_path)
                if ev.file_size_bytes is not None and verified_bytes != ev.file_size_bytes:
                    raise EvidenceStorageError(
                        f"Evidence artifact size mismatch ({verified_bytes} != {ev.file_size_bytes})."
                    )
            for outcome in outcomes:
                for ev in outcome.evidence:
                    store.verify_artifact(ev.storage_path)

            started_at = datetime.fromisoformat(payload["started_at"]) if payload.get("started_at") else fallback_started_at
            completed_at = (
                datetime.fromisoformat(payload["completed_at"]) if payload.get("completed_at") else datetime.now(timezone.utc)
            )
            if completed_at < started_at:
                completed_at = started_at
            status_enum = ExecutionStatus.CANCELLED if was_cancelled else ExecutionStatus(status_raw)
            metadata = dict(payload.get("metadata") or {})
            metadata["forced_termination"] = forced_termination
            metadata.setdefault("process_pid", worker_pid)
            metadata.setdefault("browser_type", plan.browser_type.value)
            metadata.setdefault("headless", plan.headless)
            metadata.setdefault("allocated_contexts", plan.allocated_contexts)
            metadata.setdefault("failure_policy", plan.failure_policy)
            metadata.setdefault("workflow_execution_implemented", True)
            metadata.setdefault("evidence_capture_implemented", True)
            metadata.setdefault("worker_status", status_enum.value)

            return EngineExecutionResult(
                engine_type=self.engine_type,
                status=status_enum,
                started_at=started_at,
                completed_at=completed_at,
                step_outcomes=outcomes,
                metrics=metrics,
                evidence=evidence_refs,
                error_message=payload.get("error_message"),
                metadata=metadata,
            )
        except EvidenceStorageError as exc:
            raise EngineExecutionFailedError(
                f"Evidence artifact verification failed: {exc}",
                engine_type=self.engine_type.value,
                error_code="EVIDENCE_VERIFICATION_FAILED",
            ) from exc
        except (ValueError, ValidationError) as exc:
            raise EngineExecutionFailedError(
                f"Failed to validate Playwright worker result contract: {type(exc).__name__}",
                engine_type=self.engine_type.value,
                error_code="PLAYWRIGHT_CONTRACT_VALIDATION_FAILED",
            ) from exc

    def execute(
        self,
        test_run_id: uuid.UUID,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> EngineExecutionResult:
        """
        Launch a dedicated Playwright worker process, create isolated contexts/pages,
        and cleanly tear down resources (workflow steps are not executed in Phase 3.2).
        """
        spec, _ = self._detect_playwright_package()
        if spec is None:
            raise EngineUnavailableError(
                f"Python package '{self._playwright_module_name}' is not installed.",
                engine_type=self.engine_type.value,
                error_code="PLAYWRIGHT_PACKAGE_MISSING",
            )

        plan, serialized_tasks = self._build_validated_plan_and_tasks(target_base_url, tasks, configuration_snapshot)

        health = self.health_check(browser_type=plan.browser_type)
        if not health.available:
            raise EngineUnavailableError(
                health.details.get("reason", "Playwright browser runtime is unavailable."),
                engine_type=self.engine_type.value,
                error_code=str(health.details.get("error_code") or "BROWSER_BINARY_MISSING"),
            )

        started_at = datetime.now(timezone.utc)

        with self._lock:
            if test_run_id in self._pre_cancelled_runs:
                self._pre_cancelled_runs.discard(test_run_id)
                now = datetime.now(timezone.utc)
                return EngineExecutionResult(
                    engine_type=self.engine_type,
                    status=ExecutionStatus.CANCELLED,
                    started_at=started_at,
                    completed_at=max(started_at, now),
                    error_message="Execution cancelled prior to browser worker startup.",
                    metadata={"runtime_ready": False, "workflow_execution_implemented": True},
                )

        with tempfile.TemporaryDirectory(prefix=f"tp_pw_{test_run_id.hex[:8]}_") as tmp_dir:
            tmp_path = Path(tmp_dir)
            input_path = tmp_path / "input.json"
            output_path = tmp_path / "output.json"
            stop_flag_path = tmp_path / "stop.flag"

            ipc_payload = {
                "test_run_id": str(test_run_id),
                "target_base_url": plan.target_base_url,
                "browser_type": plan.browser_type.value,
                "headless": plan.headless,
                "navigation_timeout_ms": plan.navigation_timeout_ms,
                "action_timeout_ms": plan.action_timeout_ms,
                "max_browser_contexts": plan.max_browser_contexts,
                "allocated_contexts": plan.allocated_contexts,
                "isolate_contexts_per_run": plan.isolate_contexts_per_run,
                "failure_policy": plan.failure_policy,
                "execute_workflow_steps": plan.execute_workflow_steps,
                "runtime_hold_seconds": plan.runtime_hold_seconds,
                "evidence_root_dir": str(self._evidence_root_dir),
                "max_screenshot_bytes": plan.max_screenshot_bytes,
                "max_dom_snapshot_bytes": plan.max_dom_snapshot_bytes,
                "tasks": serialized_tasks,
            }
            input_path.write_text(json.dumps(ipc_payload), encoding="utf-8")

            child_env = os.environ.copy()
            existing_pp = child_env.get("PYTHONPATH", "")
            child_env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else str(REPO_ROOT)

            cmd = [
                sys.executable,
                str(self._worker_entrypoint),
                "--input",
                str(input_path),
                "--output",
                str(output_path),
                "--stop-flag",
                str(stop_flag_path),
            ]

            logger.info(
                "playwright_worker_spawning",
                test_run_id=str(test_run_id),
                browser_type=plan.browser_type.value,
                headless=plan.headless,
                allocated_contexts=plan.allocated_contexts,
            )

            proc = subprocess.Popen(
                cmd,
                env=child_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(REPO_ROOT),
            )
            handle = _ActiveBrowserWorkerHandle(
                test_run_id=test_run_id,
                process=proc,
                stop_flag_path=stop_flag_path,
            )

            with self._lock:
                self._active_workers[test_run_id] = handle

            budget = plan.step_budget_seconds if self._startup_timeout_seconds >= 5.0 else 0.0
            hard_deadline = time.monotonic() + self._startup_timeout_seconds + plan.runtime_hold_seconds + budget
            cancel_deadline: Optional[float] = None
            timed_out = False
            forced_termination = False

            try:
                while True:
                    rc = proc.poll()
                    if rc is not None:
                        break

                    now_mono = time.monotonic()

                    if handle.cancel_requested:
                        if cancel_deadline is None:
                            cancel_deadline = now_mono + self._grace_period_seconds
                        elif now_mono >= cancel_deadline:
                            logger.warning(
                                "playwright_worker_force_kill_after_cancel_grace",
                                test_run_id=str(test_run_id),
                            )
                            self._force_terminate_process(proc)
                            forced_termination = True
                            break

                    elif now_mono >= hard_deadline:
                        timed_out = True
                        logger.error("playwright_worker_startup_timeout", test_run_id=str(test_run_id))
                        self._signal_graceful_stop(handle)
                        timeout_grace_end = time.monotonic() + min(self._grace_period_seconds, 1.0)
                        while proc.poll() is None and time.monotonic() < timeout_grace_end:
                            time.sleep(self._poll_interval_seconds)
                        if proc.poll() is None:
                            self._force_terminate_process(proc)
                            forced_termination = True
                        break

                    time.sleep(self._poll_interval_seconds)

                returncode = proc.poll() if proc.poll() is not None else -1
            finally:
                with self._lock:
                    self._active_workers.pop(test_run_id, None)
                    self._pre_cancelled_runs.discard(test_run_id)
                if proc.poll() is None:
                    self._force_terminate_process(proc)
                for pipe in (proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except Exception:
                            pass

            if timed_out:
                raise EngineExecutionFailedError(
                    "Playwright worker exceeded maximum configured startup timeout.",
                    engine_type=self.engine_type.value,
                    error_code="PLAYWRIGHT_STARTUP_TIMEOUT",
                )

            result = self._parse_worker_output(
                output_path=output_path,
                returncode=returncode,
                worker_pid=proc.pid,
                was_cancelled=handle.cancel_requested,
                forced_termination=forced_termination,
                fallback_started_at=started_at,
                plan=plan,
            )

            logger.info(
                "playwright_worker_finished",
                test_run_id=str(test_run_id),
                status=result.status.value,
                forced_termination=forced_termination,
            )
            return result

    def active_run_ids(self) -> List[uuid.UUID]:
        """Return currently active Playwright test_run_ids tracked by this engine."""
        with self._lock:
            return list(self._active_workers.keys())

    def cancel(self, test_run_id: uuid.UUID) -> bool:
        """Request graceful cancellation for an active Playwright worker (isolated by test_run_id)."""
        with self._lock:
            handle = self._active_workers.get(test_run_id)
            if handle is None:
                return False
            self._signal_graceful_stop(handle)
            return True


def register_playwright_engine(
    manager: ExecutionManager,
    engine: Optional[PlaywrightExecutionEngine] = None,
) -> PlaywrightExecutionEngine:
    """Register a PlaywrightExecutionEngine with ExecutionManager without launching any browser."""
    adapter = engine or PlaywrightExecutionEngine()
    manager.register_engine(adapter)
    return adapter
