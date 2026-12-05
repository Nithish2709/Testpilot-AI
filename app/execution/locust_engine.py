"""Locust execution engine adapter and programmatic local runner (Phase 1.2 + Phase 2.1).

Strictly validates target URLs, workload limits, and declarative HTTP workflow steps
without using eval()/exec(), without hardcoding scenarios, and without logging
sensitive headers, tokens, credentials, or request payloads.
"""

from datetime import datetime, timezone
import importlib
import importlib.metadata
import importlib.util
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse
import uuid
from pydantic import BaseModel, Field
from app.core.exceptions import SSRFBlockedError
from app.core.logging import get_logger
from app.core.security import validate_target_url
from app.execution.base import ExecutionEngine
from app.execution.contracts import (
    EngineExecutionResult,
    EngineHealthStatus,
    EngineTaskSpec,
    EngineType,
    ExecutionStatus,
    MetricSample,
    StepOutcome,
    StepStatus,
    WorkflowStepSpec,
)
from app.execution.exceptions import (
    EngineExecutionFailedError,
    EngineUnavailableError,
    InvalidExecutionConfigError,
)
from app.execution.manager import ExecutionManager

logger = get_logger("locust_engine")

ALLOWED_HTTP_METHODS: Set[str] = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
MAX_VIRTUAL_USERS = 500
MAX_DURATION_SECONDS = 86400
MAX_SPAWN_RATE = 500.0
DEFAULT_MAX_RECORDED_STEP_OUTCOMES = 500


class LocustRunPlan(BaseModel):
    """Validated, declarative Locust workload configuration derived from ExecutionRequest inputs."""

    target_base_url: str
    virtual_users: int = Field(ge=1, le=MAX_VIRTUAL_USERS)
    duration_seconds: int = Field(gt=0, le=MAX_DURATION_SECONDS)
    ramp_up_seconds: int = Field(default=0, ge=0, le=MAX_DURATION_SECONDS)
    spawn_rate: float = Field(gt=0.0, le=MAX_SPAWN_RATE)
    tasks_count: int = Field(ge=1)


def _extract_nested_field(data: Any, dotted_path: str) -> Tuple[bool, Any]:
    """Safely look up a dotted key path inside a JSON dictionary/list."""
    current = data
    for segment in dotted_path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        elif isinstance(current, list):
            try:
                idx = int(segment)
                current = current[idx]
            except (ValueError, IndexError):
                return False, None
        else:
            return False, None
    return True, current


def evaluate_step_assertions(response: Any, latency_ms: float, assertions: List[Dict[str, Any]]) -> Tuple[bool, Optional[str], Optional[Any], Optional[Any]]:
    """
    Evaluate declarative WorkflowStepSpec assertions against an HTTP response.

    Returns (passed, error_message, expected_value, actual_value).
    Never uses eval() or exec().
    """
    if not assertions:
        passed = 100 <= int(getattr(response, "status_code", 0) or 0) < 400
        if not passed:
            return False, f"Unexpected HTTP status {getattr(response, 'status_code', None)}", "< 400", getattr(response, "status_code", None)
        return True, None, None, None

    for rule in assertions:
        rule_type = str(rule.get("type") or "").strip().lower()
        if not rule_type and "expected_status" in rule:
            rule_type = "status_code"
        expected = rule.get("expected", rule.get("expected_status"))

        if rule_type == "status_code":
            actual_status = getattr(response, "status_code", None)
            allowed = expected if isinstance(expected, list) else [expected]
            if actual_status not in allowed:
                return False, f"Expected HTTP status {expected}, got {actual_status}", expected, actual_status

        elif rule_type == "max_latency_ms":
            if expected is not None and latency_ms > float(expected):
                return False, f"Latency {latency_ms:.2f}ms exceeded threshold {expected}ms", expected, round(latency_ms, 2)

        elif rule_type == "contains":
            body_text = getattr(response, "text", "") or ""
            if str(expected) not in body_text:
                return False, f"Response body did not contain expected substring.", str(expected), None

        elif rule_type in ("json_equals", "json_exists"):
            field = str(rule.get("field") or "")
            try:
                body_json = response.json()
            except Exception:
                return False, "Response body is not valid JSON for JSON assertion.", expected, None
            found, actual_val = _extract_nested_field(body_json, field)
            if not found:
                return False, f"Expected JSON field '{field}' not found.", field, None
            if rule_type == "json_equals" and actual_val != expected:
                return False, f"JSON field '{field}' expected {expected!r}, got {actual_val!r}", expected, actual_val

    return True, None, None, None


class LocustExecutionEngine(ExecutionEngine):
    """
    ExecutionEngine adapter for single-process programmatic Locust load simulation.

    Converts validated declarative WorkflowStepSpec lists into dynamic Locust HttpUser
    classes without eval()/exec(), drives a local Environment + Runner, enforces duration
    and cancellation, and maps observed Locust stats into EngineExecutionResult.
    """

    def __init__(
        self,
        locust_module_name: str = "locust",
        http_adapter_factory: Optional[Callable[[], Any]] = None,
        max_recorded_step_outcomes: int = DEFAULT_MAX_RECORDED_STEP_OUTCOMES,
    ) -> None:
        self._locust_module_name = locust_module_name
        self._http_adapter_factory = http_adapter_factory
        self._max_recorded_step_outcomes = max(1, max_recorded_step_outcomes)
        self._lock = threading.Lock()
        self._active_runners: Dict[uuid.UUID, Any] = {}
        self._cancelled_runs: Set[uuid.UUID] = set()

    @property
    def engine_type(self) -> EngineType:
        return EngineType.LOCUST

    @property
    def engine_name(self) -> str:
        return "Locust API Simulation Engine"

    def _detect_locust_version(self) -> Optional[str]:
        spec = importlib.util.find_spec(self._locust_module_name)
        if spec is None:
            return None
        try:
            return importlib.metadata.version(self._locust_module_name)
        except importlib.metadata.PackageNotFoundError:
            return "installed"

    def health_check(self) -> EngineHealthStatus:
        """Verify whether the Locust runtime dependency is installed and importable."""
        version = self._detect_locust_version()
        if version is None:
            return EngineHealthStatus(
                engine_type=self.engine_type,
                engine_name=self.engine_name,
                available=False,
                version=None,
                details={"reason": f"Python package '{self._locust_module_name}' is not installed."},
            )
        return EngineHealthStatus(
            engine_type=self.engine_type,
            engine_name=self.engine_name,
            available=True,
            version=version,
            details={"module": self._locust_module_name},
        )

    def _load_locust_runtime(self) -> Dict[str, Any]:
        """Lazily import Locust & gevent with monkey-patching skipped when embedded in a host process."""
        if not self._detect_locust_version():
            raise EngineUnavailableError(
                f"Python package '{self._locust_module_name}' is not installed.",
                engine_type=self.engine_type.value,
            )
        os.environ.setdefault("LOCUST_SKIP_MONKEY_PATCH", "1")
        gevent = importlib.import_module("gevent")
        locust_mod = importlib.import_module(self._locust_module_name)
        env_mod = importlib.import_module(f"{self._locust_module_name}.env")
        event_mod = importlib.import_module(f"{self._locust_module_name}.event")
        return {
            "gevent": gevent,
            "locust": locust_mod,
            "Environment": env_mod.Environment,
            "Events": event_mod.Events,
            "HttpUser": locust_mod.HttpUser,
            "SequentialTaskSet": locust_mod.SequentialTaskSet,
            "task": locust_mod.task,
            "between": locust_mod.between,
        }

    def _validate_target_base_url(self, target_base_url: str) -> str:
        try:
            return validate_target_url(target_base_url, resolve_dns=True)
        except SSRFBlockedError as exc:
            raise InvalidExecutionConfigError(
                f"Target URL blocked by SSRF security policy: {exc.message}",
                engine_type=self.engine_type.value,
            ) from exc

    def _validate_step_target(self, step: WorkflowStepSpec, base_url: str) -> None:
        if not step.target or not step.target.strip():
            raise InvalidExecutionConfigError(
                f"Step {step.step_order} ('{step.action}') requires a non-empty HTTP endpoint target.",
                engine_type=self.engine_type.value,
            )

        target = step.target.strip()
        if any(ch.isspace() for ch in target):
            raise InvalidExecutionConfigError(
                f"Step {step.step_order} endpoint target contains invalid whitespace characters.",
                engine_type=self.engine_type.value,
            )

        parsed_target = urlparse(target)
        if parsed_target.scheme or parsed_target.netloc:
            try:
                validate_target_url(target, resolve_dns=True)
            except SSRFBlockedError as exc:
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} target disallowed by SSRF policy: {exc.message}",
                    engine_type=self.engine_type.value,
                ) from exc

            parsed_base = urlparse(base_url)
            if (
                parsed_target.scheme.lower() != parsed_base.scheme.lower()
                or parsed_target.netloc.lower() != parsed_base.netloc.lower()
            ):
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} absolute target origin must match authorized target_base_url.",
                    engine_type=self.engine_type.value,
                )
        elif not target.startswith("/"):
            raise InvalidExecutionConfigError(
                f"Step {step.step_order} relative target '{target}' must start with '/'.",
                engine_type=self.engine_type.value,
            )

    def _validate_task(self, task: EngineTaskSpec, base_url: str) -> None:
        if task.engine_type != EngineType.LOCUST:
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' has engine_type '{task.engine_type.value}', expected 'locust'.",
                engine_type=self.engine_type.value,
            )

        if not (1 <= task.virtual_users <= MAX_VIRTUAL_USERS):
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' virtual_users must be between 1 and {MAX_VIRTUAL_USERS}.",
                engine_type=self.engine_type.value,
            )

        if not task.steps:
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' must define at least one workflow step.",
                engine_type=self.engine_type.value,
            )

        required_params = task.execution_parameters.get("required_parameters")
        if required_params is not None and not isinstance(required_params, list):
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' execution_parameters.required_parameters must be a list of parameter names.",
                engine_type=self.engine_type.value,
            )

        supplied_params = task.execution_parameters.get("params") or {}
        if not isinstance(supplied_params, dict):
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' execution_parameters.params must be a key-value mapping.",
                engine_type=self.engine_type.value,
            )

        headers_param = task.execution_parameters.get("headers")
        if headers_param is not None and not isinstance(headers_param, dict):
            raise InvalidExecutionConfigError(
                f"Task '{task.task_id}' execution_parameters.headers must be a key-value mapping.",
                engine_type=self.engine_type.value,
            )

        require_payload = bool(task.execution_parameters.get("require_payload", False))

        for step in task.steps:
            method = (step.method or "").strip().upper()
            if not method or method not in ALLOWED_HTTP_METHODS:
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} in task '{task.task_id}' specifies invalid or missing HTTP method '{step.method}'.",
                    engine_type=self.engine_type.value,
                )

            self._validate_step_target(step, base_url)

            if require_payload and method in {"POST", "PUT", "PATCH"} and step.payload is None:
                raise InvalidExecutionConfigError(
                    f"Step {step.step_order} ({method}) in task '{task.task_id}' requires a request payload.",
                    engine_type=self.engine_type.value,
                )

        if required_params:
            combined_keys = set(supplied_params.keys()) | {
                k for s in task.steps for k in (s.payload or {}).keys()
            }
            missing = [str(p) for p in required_params if p not in combined_keys]
            if missing:
                raise InvalidExecutionConfigError(
                    f"Task '{task.task_id}' is missing required request parameters: {', '.join(missing)}.",
                    engine_type=self.engine_type.value,
                )

    def build_validated_plan(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> LocustRunPlan:
        """Validate all inputs and return a declarative LocustRunPlan without touching secrets or executing code."""
        safe_url = self._validate_target_base_url(target_base_url)

        if not tasks:
            raise InvalidExecutionConfigError(
                "Locust engine requires at least one assigned EngineTaskSpec.",
                engine_type=self.engine_type.value,
            )

        for task in tasks:
            self._validate_task(task, safe_url)

        allocated_vus = sum(t.virtual_users for t in tasks)
        snap = configuration_snapshot or {}

        snapshot_vus = snap.get("virtual_users", allocated_vus)
        if not isinstance(snapshot_vus, int) or isinstance(snapshot_vus, bool) or not (1 <= snapshot_vus <= MAX_VIRTUAL_USERS):
            raise InvalidExecutionConfigError(
                f"configuration_snapshot.virtual_users must be an integer between 1 and {MAX_VIRTUAL_USERS}.",
                engine_type=self.engine_type.value,
            )
        if allocated_vus > snapshot_vus:
            raise InvalidExecutionConfigError(
                f"Sum of task virtual_users ({allocated_vus}) exceeds configured virtual_users ({snapshot_vus}).",
                engine_type=self.engine_type.value,
            )

        duration_seconds = snap.get("duration_seconds")
        if not isinstance(duration_seconds, int) or isinstance(duration_seconds, bool) or not (1 <= duration_seconds <= MAX_DURATION_SECONDS):
            raise InvalidExecutionConfigError(
                f"configuration_snapshot.duration_seconds must be an integer between 1 and {MAX_DURATION_SECONDS}.",
                engine_type=self.engine_type.value,
            )

        ramp_up_seconds = snap.get("ramp_up_seconds", 0)
        if not isinstance(ramp_up_seconds, int) or isinstance(ramp_up_seconds, bool) or ramp_up_seconds < 0:
            raise InvalidExecutionConfigError(
                "configuration_snapshot.ramp_up_seconds must be a non-negative integer.",
                engine_type=self.engine_type.value,
            )
        if ramp_up_seconds > duration_seconds:
            raise InvalidExecutionConfigError(
                "configuration_snapshot.ramp_up_seconds cannot exceed duration_seconds.",
                engine_type=self.engine_type.value,
            )

        raw_spawn_rate = snap.get("spawn_rate")
        if raw_spawn_rate is not None:
            if not isinstance(raw_spawn_rate, (int, float)) or isinstance(raw_spawn_rate, bool) or raw_spawn_rate <= 0:
                raise InvalidExecutionConfigError(
                    "configuration_snapshot.spawn_rate must be a positive number.",
                    engine_type=self.engine_type.value,
                )
            if float(raw_spawn_rate) > MAX_SPAWN_RATE:
                raise InvalidExecutionConfigError(
                    f"configuration_snapshot.spawn_rate cannot exceed {MAX_SPAWN_RATE} users/sec.",
                    engine_type=self.engine_type.value,
                )
            spawn_rate = float(raw_spawn_rate)
        elif ramp_up_seconds > 0:
            spawn_rate = round(max(0.1, min(MAX_SPAWN_RATE, float(snapshot_vus) / float(ramp_up_seconds))), 4)
        else:
            spawn_rate = float(min(MAX_SPAWN_RATE, snapshot_vus))

        return LocustRunPlan(
            target_base_url=safe_url,
            virtual_users=snapshot_vus,
            duration_seconds=duration_seconds,
            ramp_up_seconds=ramp_up_seconds,
            spawn_rate=spawn_rate,
            tasks_count=len(tasks),
        )

    def validate_configuration(
        self,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> None:
        """Validate Locust configuration and workflow definitions prior to execution."""
        plan = self.build_validated_plan(target_base_url, tasks, configuration_snapshot)
        logger.info(
            "locust_configuration_validated",
            virtual_users=plan.virtual_users,
            duration_seconds=plan.duration_seconds,
            spawn_rate=plan.spawn_rate,
            tasks_count=plan.tasks_count,
        )

    def _build_user_classes(
        self,
        runtime: Dict[str, Any],
        tasks: List[EngineTaskSpec],
    ) -> List[type]:
        """Build dynamic Locust HttpUser classes cleanly from declarative EngineTaskSpecs."""
        HttpUser = runtime["HttpUser"]
        SequentialTaskSet = runtime["SequentialTaskSet"]
        task_decorator = runtime["task"]
        between = runtime["between"]
        adapter_factory = self._http_adapter_factory

        user_classes: List[type] = []
        for idx, spec in enumerate(tasks, start=1):
            ordered_steps = sorted(spec.steps, key=lambda s: s.step_order)
            default_headers = dict(spec.execution_parameters.get("headers") or {})
            default_params = dict(spec.execution_parameters.get("params") or {})

            min_wait_s = max(0.01, float(spec.execution_parameters.get("min_think_time_ms", 20)) / 1000.0)
            max_wait_s = max(min_wait_s, float(spec.execution_parameters.get("max_think_time_ms", 50)) / 1000.0)

            def _make_task_method(task_spec: EngineTaskSpec, steps_list: List[WorkflowStepSpec], base_headers: Dict[str, Any], base_params: Dict[str, Any]):
                def _run_sequence(task_self) -> None:
                    for step in steps_list:
                        method = (step.method or "GET").strip().upper()
                        target = (step.target or "/").strip()
                        step_label = f"{task_spec.persona_name or task_spec.task_id[:8]}:{step.step_order}:{step.action}"[:150]
                        timeout_s = max(0.1, float(step.timeout_ms) / 1000.0)

                        req_kwargs: Dict[str, Any] = {
                            "timeout": timeout_s,
                            "catch_response": True,
                            "name": step_label,
                            "context": {
                                "task_id": task_spec.task_id,
                                "step_order": step.step_order,
                                "test_name": step_label,
                            },
                        }
                        if base_headers:
                            req_kwargs["headers"] = base_headers

                        if method in {"GET", "HEAD", "DELETE", "OPTIONS"}:
                            merged_params = dict(base_params)
                            if isinstance(step.payload, dict):
                                merged_params.update(step.payload)
                            if merged_params:
                                req_kwargs["params"] = merged_params
                        else:
                            if base_params:
                                req_kwargs["params"] = base_params
                            if step.payload is not None:
                                req_kwargs["json"] = step.payload

                        req_start = time.perf_counter()
                        with task_self.client.request(method, target, **req_kwargs) as response:
                            elapsed_ms = (time.perf_counter() - req_start) * 1000.0
                            passed, err_msg, expected_v, actual_v = evaluate_step_assertions(
                                response, elapsed_ms, step.assertions
                            )
                            if isinstance(req_kwargs.get("context"), dict):
                                req_kwargs["context"]["http_status_code"] = getattr(response, "status_code", None)
                                req_kwargs["context"]["expected_value"] = expected_v
                                req_kwargs["context"]["actual_value"] = actual_v

                            if passed:
                                response.success()
                            else:
                                response.failure(err_msg or "Step assertion failed")

                return task_decorator(_run_sequence)

            task_set_cls = type(
                f"TestPilotTaskSet_{idx}",
                (SequentialTaskSet,),
                {"run_workflow": _make_task_method(spec, ordered_steps, default_headers, default_params)},
            )

            def _make_on_start(factory: Optional[Callable[[], Any]]):
                def _on_start(user_self) -> None:
                    if factory is not None:
                        adapter = factory()
                        user_self.client.mount("https://", adapter)
                        user_self.client.mount("http://", adapter)

                return _on_start

            user_cls = type(
                f"TestPilotLocustUser_{idx}",
                (HttpUser,),
                {
                    "weight": spec.virtual_users,
                    "wait_time": between(min_wait_s, max_wait_s),
                    "tasks": [task_set_cls],
                    "on_start": _make_on_start(adapter_factory),
                },
            )
            user_classes.append(user_cls)

        return user_classes

    @staticmethod
    def _collect_metrics(stats: Any, duration_actual_s: float) -> List[MetricSample]:
        """Map genuine Locust environment statistics into MetricSample contracts."""
        total = stats.total
        total_requests = int(total.num_requests)
        failed_requests = int(total.num_failures)
        successful_requests = max(0, total_requests - failed_requests)

        samples: List[MetricSample] = [
            MetricSample(metric_name="total_requests", metric_value=float(total_requests), unit="count"),
            MetricSample(metric_name="successful_requests", metric_value=float(successful_requests), unit="count"),
            MetricSample(metric_name="failed_requests", metric_value=float(failed_requests), unit="count"),
            MetricSample(metric_name="avg_response_time", metric_value=round(float(total.avg_response_time), 3), unit="ms"),
            MetricSample(
                metric_name="min_response_time",
                metric_value=round(float(total.min_response_time or 0.0), 3),
                unit="ms",
            ),
            MetricSample(metric_name="max_response_time", metric_value=round(float(total.max_response_time), 3), unit="ms"),
            MetricSample(metric_name="throughput", metric_value=round(float(total.total_rps), 4), unit="requests_per_second"),
            MetricSample(metric_name="error_rate", metric_value=round(float(total.fail_ratio) * 100.0, 4), unit="percent"),
            MetricSample(metric_name="execution_duration", metric_value=round(duration_actual_s, 3), unit="seconds"),
        ]

        for (_, method), entry in stats.entries.items():
            labels = {"endpoint": entry.name, "method": method}
            samples.append(
                MetricSample(
                    metric_name="step_avg_response_time",
                    metric_value=round(float(entry.avg_response_time), 3),
                    unit="ms",
                    labels=labels,
                )
            )
            samples.append(
                MetricSample(
                    metric_name="step_requests",
                    metric_value=float(entry.num_requests),
                    unit="count",
                    labels=labels,
                )
            )
        return samples

    def execute(
        self,
        test_run_id: uuid.UUID,
        target_base_url: str,
        tasks: List[EngineTaskSpec],
        configuration_snapshot: Dict[str, Any],
    ) -> EngineExecutionResult:
        """
        Execute validated declarative workflows concurrently using Locust's programmatic runner.

        Shuts down cleanly at duration expiry or upon explicit cancel(test_run_id).
        """
        runtime = self._load_locust_runtime()
        plan = self.build_validated_plan(target_base_url, tasks, configuration_snapshot)

        gevent = runtime["gevent"]
        Environment = runtime["Environment"]
        Events = runtime["Events"]

        user_classes = self._build_user_classes(runtime, tasks)
        events = Events()

        outcome_lock = threading.Lock()
        recorded_outcomes: List[StepOutcome] = []
        user_errors: List[str] = []

        def _on_request(
            request_type: str,
            name: str,
            response_time: float,
            response_length: int,
            exception: Optional[BaseException] = None,
            context: Optional[Dict[str, Any]] = None,
            **kwargs: Any,
        ) -> None:
            ctx = context or {}
            status_code = ctx.get("http_status_code")
            if status_code is None and kwargs.get("response") is not None:
                status_code = getattr(kwargs["response"], "status_code", None)
                if not isinstance(status_code, int) or not (100 <= status_code <= 599):
                    status_code = None

            with outcome_lock:
                if len(recorded_outcomes) >= self._max_recorded_step_outcomes:
                    return
                recorded_outcomes.append(
                    StepOutcome(
                        task_id=str(ctx.get("task_id") or tasks[0].task_id),
                        test_name=str(ctx.get("test_name") or name)[:150],
                        status=StepStatus.PASSED if exception is None else StepStatus.FAILED,
                        latency_ms=round(max(0.0, float(response_time)), 3),
                        http_status_code=status_code if isinstance(status_code, int) and 100 <= status_code <= 599 else None,
                        error_message=str(exception) if exception is not None else None,
                        expected_value=ctx.get("expected_value"),
                        actual_value=ctx.get("actual_value"),
                    )
                )

        def _on_user_error(user_instance: Any, exception: BaseException, tb: Any) -> None:
            with outcome_lock:
                user_errors.append(f"{type(exception).__name__}: {exception}")

        events.request.add_listener(_on_request)
        events.user_error.add_listener(_on_user_error)

        env = Environment(
            user_classes=user_classes,
            events=events,
            host=plan.target_base_url,
            reset_stats=True,
            stop_timeout=5.0,
        )
        runner = env.create_local_runner()

        with self._lock:
            self._cancelled_runs.discard(test_run_id)
            self._active_runners[test_run_id] = runner

        started_at = datetime.now(timezone.utc)
        start_mono = time.monotonic()

        logger.info(
            "locust_runner_starting",
            test_run_id=str(test_run_id),
            virtual_users=plan.virtual_users,
            spawn_rate=plan.spawn_rate,
            duration_seconds=plan.duration_seconds,
        )

        stop_timer = None
        try:
            runner.start(user_count=plan.virtual_users, spawn_rate=plan.spawn_rate)
            stop_timer = gevent.spawn_later(plan.duration_seconds, runner.quit)
            if runner.greenlet is not None:
                runner.greenlet.join()
        except Exception as exc:
            logger.error("locust_runner_exception", test_run_id=str(test_run_id), error=type(exc).__name__)
            raise EngineExecutionFailedError(
                f"Locust local runner failed: {type(exc).__name__}",
                engine_type=self.engine_type.value,
            ) from exc
        finally:
            if stop_timer is not None and not stop_timer.dead:
                stop_timer.kill(block=False)
            try:
                runner.quit()
            except Exception:
                pass
            with self._lock:
                self._active_runners.pop(test_run_id, None)
                was_cancelled = test_run_id in self._cancelled_runs
                self._cancelled_runs.discard(test_run_id)

        completed_at = datetime.now(timezone.utc)
        if completed_at < started_at:
            completed_at = started_at
        actual_duration = max(0.001, time.monotonic() - start_mono)

        metrics = self._collect_metrics(env.stats, actual_duration)

        if was_cancelled:
            final_status = ExecutionStatus.CANCELLED
        elif user_errors and int(env.stats.total.num_requests) == 0:
            final_status = ExecutionStatus.FAILED
        elif user_errors:
            final_status = ExecutionStatus.PARTIAL
        else:
            final_status = ExecutionStatus.COMPLETED

        logger.info(
            "locust_runner_completed",
            test_run_id=str(test_run_id),
            status=final_status.value,
            total_requests=int(env.stats.total.num_requests),
            failed_requests=int(env.stats.total.num_failures),
            duration_seconds=round(actual_duration, 3),
        )

        return EngineExecutionResult(
            engine_type=self.engine_type,
            status=final_status,
            started_at=started_at,
            completed_at=completed_at,
            step_outcomes=recorded_outcomes,
            metrics=metrics,
            evidence=[],
            error_message=user_errors[0] if (final_status == ExecutionStatus.FAILED and user_errors) else None,
            metadata={
                "locust_version": self._detect_locust_version(),
                "virtual_users": plan.virtual_users,
                "spawn_rate": plan.spawn_rate,
                "configured_duration_seconds": plan.duration_seconds,
                "actual_duration_seconds": round(actual_duration, 3),
                "total_requests": int(env.stats.total.num_requests),
                "failed_requests": int(env.stats.total.num_failures),
                "user_errors_count": len(user_errors),
                "recorded_step_outcomes_count": len(recorded_outcomes),
            },
        )

    def cancel(self, test_run_id: uuid.UUID) -> bool:
        """Stop an active programmatic Locust runner cleanly."""
        with self._lock:
            self._cancelled_runs.add(test_run_id)
            runner = self._active_runners.get(test_run_id)
        if runner is None:
            return False
        try:
            runner.quit()
            return True
        except Exception:
            return False


def register_locust_engine(
    manager: ExecutionManager,
    engine: Optional[LocustExecutionEngine] = None,
) -> LocustExecutionEngine:
    """Register a LocustExecutionEngine instance with ExecutionManager without starting execution."""
    adapter = engine or LocustExecutionEngine()
    manager.register_engine(adapter)
    return adapter
