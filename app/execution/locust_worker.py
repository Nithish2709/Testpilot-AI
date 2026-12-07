"""Dedicated OS child-process worker for running Locust with early gevent monkey-patching.

Must be launched as a standalone child process script so gevent.monkey.patch_all()
executes BEFORE any stdlib networking, ssl, asyncio, or Locust modules are imported.
Communicates exclusively via safe JSON files (no pickle, eval, or exec).
"""

# Step 1: Patch standard library sockets/threading BEFORE any other networking/app imports
from gevent import monkey  # noqa: E402

monkey.patch_all()

import argparse  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from typing import Any, Callable, Dict, List, Optional  # noqa: E402

import gevent  # noqa: E402
import locust  # noqa: E402
from locust import HttpUser, SequentialTaskSet, between, task  # noqa: E402
from locust.env import Environment  # noqa: E402
from locust.event import Events  # noqa: E402

# Load pure-Python assertions directly without triggering parent app/package imports
_ASSERTIONS_PATH = Path(__file__).resolve().with_name("assertions.py")
_ASSERTIONS_SPEC = importlib.util.spec_from_file_location("_locust_worker_assertions", _ASSERTIONS_PATH)
if _ASSERTIONS_SPEC is None or _ASSERTIONS_SPEC.loader is None:
    raise RuntimeError(f"Failed to load assertions module from {_ASSERTIONS_PATH}")
_ASSERTIONS_MOD = importlib.util.module_from_spec(_ASSERTIONS_SPEC)
_ASSERTIONS_SPEC.loader.exec_module(_ASSERTIONS_MOD)
evaluate_step_assertions = _ASSERTIONS_MOD.evaluate_step_assertions  # noqa: E402


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, default=str), encoding="utf-8")
    os.replace(tmp_path, path)


def build_user_classes_from_plan(
    tasks_data: List[Dict[str, Any]],
    http_adapter_factory: Optional[Callable[[], Any]] = None,
    on_user_start: Optional[Callable[[str], None]] = None,
) -> List[type]:
    """Construct dynamic Locust HttpUser classes with exact fixed_count allocation from JSON task specs."""
    user_classes: List[type] = []
    for idx, spec in enumerate(tasks_data, start=1):
        steps = sorted(spec.get("steps") or [], key=lambda s: int(s.get("step_order", 0)))
        exec_params = spec.get("execution_parameters") or {}
        default_headers = dict(exec_params.get("headers") or {})
        default_params = dict(exec_params.get("params") or {})

        min_wait_s = max(0.01, float(exec_params.get("min_think_time_ms", 20)) / 1000.0)
        max_wait_s = max(min_wait_s, float(exec_params.get("max_think_time_ms", 50)) / 1000.0)
        task_id = str(spec["task_id"])
        workflow_id = str(spec.get("workflow_id") or "")
        persona_label = str(spec.get("persona_name") or task_id[:8])
        fixed_count = int(spec["virtual_users"])
        if fixed_count < 1:
            raise ValueError(f"Task '{task_id}' virtual_users must be >= 1, got {fixed_count}.")

        def _make_task_method(
            t_id: str,
            p_label: str,
            steps_list: List[Dict[str, Any]],
            base_headers: Dict[str, Any],
            base_params: Dict[str, Any],
        ):
            def _run_sequence(task_self) -> None:
                for step in steps_list:
                    method = str(step.get("method") or "GET").strip().upper()
                    target = str(step.get("target") or "/").strip()
                    step_order = int(step.get("step_order", 1))
                    action = str(step.get("action") or "request")
                    step_label = f"{p_label}:{step_order}:{action}"[:150]
                    timeout_s = max(0.1, float(step.get("timeout_ms", 30000)) / 1000.0)
                    payload = step.get("payload")
                    assertions = list(step.get("assertions") or [])

                    req_kwargs: Dict[str, Any] = {
                        "timeout": timeout_s,
                        "catch_response": True,
                        "name": step_label,
                        "context": {
                            "task_id": t_id,
                            "step_order": step_order,
                            "test_name": step_label,
                        },
                    }
                    if base_headers:
                        req_kwargs["headers"] = base_headers

                    if method in {"GET", "HEAD", "DELETE", "OPTIONS"}:
                        merged_params = dict(base_params)
                        if isinstance(payload, dict):
                            merged_params.update(payload)
                        if merged_params:
                            req_kwargs["params"] = merged_params
                    else:
                        if base_params:
                            req_kwargs["params"] = base_params
                        if payload is not None:
                            req_kwargs["json"] = payload

                    req_start = time.perf_counter()
                    with task_self.client.request(method, target, **req_kwargs) as response:
                        elapsed_ms = (time.perf_counter() - req_start) * 1000.0
                        passed, err_msg, expected_v, actual_v = evaluate_step_assertions(
                            response, elapsed_ms, assertions
                        )
                        ctx = req_kwargs.get("context")
                        if isinstance(ctx, dict):
                            ctx["http_status_code"] = getattr(response, "status_code", None)
                            ctx["expected_value"] = expected_v
                            ctx["actual_value"] = actual_v

                        if passed:
                            response.success()
                        else:
                            response.failure(err_msg or "Step assertion failed")

            return task(_run_sequence)

        task_set_cls = type(
            f"TestPilotTaskSet_{idx}",
            (SequentialTaskSet,),
            {"run_workflow": _make_task_method(task_id, persona_label, steps, default_headers, default_params)},
        )

        cls_name = f"TestPilotLocustUser_{idx}"

        def _make_on_start(
            factory: Optional[Callable[[], Any]],
            start_cb: Optional[Callable[[str], None]],
            user_cls_name: str,
        ):
            def _on_start(user_self) -> None:
                if start_cb is not None:
                    start_cb(user_cls_name)
                if factory is not None:
                    adapter = factory()
                    user_self.client.mount("https://", adapter)
                    user_self.client.mount("http://", adapter)

            return _on_start

        user_cls = type(
            cls_name,
            (HttpUser,),
            {
                "fixed_count": fixed_count,
                "weight": 1,
                "wait_time": between(min_wait_s, max_wait_s),
                "tasks": [task_set_cls],
                "on_start": _make_on_start(http_adapter_factory, on_user_start, cls_name),
                "_testpilot_task_id": task_id,
                "_testpilot_workflow_id": workflow_id,
                "_testpilot_persona_name": persona_label,
                "_testpilot_requested_virtual_users": fixed_count,
            },
        )
        user_classes.append(user_cls)

    return user_classes


def _collect_metrics(
    stats: Any,
    duration_actual_s: float,
    actual_spawned_virtual_users: int,
) -> List[Dict[str, Any]]:
    total = stats.total
    total_requests = int(total.num_requests)
    failed_requests = int(total.num_failures)
    successful_requests = max(0, total_requests - failed_requests)

    samples: List[Dict[str, Any]] = [
        {"metric_name": "total_requests", "metric_value": float(total_requests), "unit": "count", "labels": {}},
        {"metric_name": "successful_requests", "metric_value": float(successful_requests), "unit": "count", "labels": {}},
        {"metric_name": "failed_requests", "metric_value": float(failed_requests), "unit": "count", "labels": {}},
        {
            "metric_name": "actual_spawned_virtual_users",
            "metric_value": float(actual_spawned_virtual_users),
            "unit": "count",
            "labels": {},
        },
        {
            "metric_name": "avg_response_time",
            "metric_value": round(float(total.avg_response_time), 3),
            "unit": "ms",
            "labels": {},
        },
        {
            "metric_name": "min_response_time",
            "metric_value": round(float(total.min_response_time or 0.0), 3),
            "unit": "ms",
            "labels": {},
        },
        {
            "metric_name": "max_response_time",
            "metric_value": round(float(total.max_response_time), 3),
            "unit": "ms",
            "labels": {},
        },
        {
            "metric_name": "throughput",
            "metric_value": round(float(total.total_rps), 4),
            "unit": "requests_per_second",
            "labels": {},
        },
        {
            "metric_name": "error_rate",
            "metric_value": round(float(total.fail_ratio) * 100.0, 4),
            "unit": "percent",
            "labels": {},
        },
        {
            "metric_name": "execution_duration",
            "metric_value": round(duration_actual_s, 3),
            "unit": "seconds",
            "labels": {},
        },
    ]

    for (_, method), entry in stats.entries.items():
        labels = {"endpoint": entry.name, "method": method}
        samples.append(
            {
                "metric_name": "step_avg_response_time",
                "metric_value": round(float(entry.avg_response_time), 3),
                "unit": "ms",
                "labels": labels,
            }
        )
        samples.append(
            {
                "metric_name": "step_requests",
                "metric_value": float(entry.num_requests),
                "unit": "count",
                "labels": labels,
            }
        )
    return samples


def run_worker_from_files(
    input_path: Path,
    output_path: Path,
    stop_flag_path: Path,
    http_adapter_factory: Optional[Callable[[], Any]] = None,
) -> int:
    """Execute validated declarative JSON plan in this isolated Locust process and write JSON output."""
    started_at = datetime.now(timezone.utc)
    start_mono = time.monotonic()

    try:
        plan_data = json.loads(input_path.read_text(encoding="utf-8"))
        tasks_data = list(plan_data.get("tasks") or [])
        virtual_users = int(plan_data["virtual_users"])
        spawn_rate = float(plan_data["spawn_rate"])
        duration_seconds = float(plan_data["duration_seconds"])
        target_base_url = str(plan_data["target_base_url"])
        max_outcomes = max(1, int(plan_data.get("max_recorded_step_outcomes", 500)))
    except Exception as exc:
        now = datetime.now(timezone.utc)
        _write_json_atomic(
            output_path,
            {
                "success": False,
                "status": "failed",
                "started_at": started_at.isoformat(),
                "completed_at": now.isoformat(),
                "error_code": "WORKER_INVALID_INPUT",
                "error_message": f"Failed to parse worker JSON input: {type(exc).__name__}",
                "metadata": {},
            },
        )
        return 2

    user_classes_lock = threading.Lock()
    started_user_counts: Dict[str, int] = {}

    def _on_user_start(user_cls_name: str) -> None:
        with user_classes_lock:
            started_user_counts[user_cls_name] = started_user_counts.get(user_cls_name, 0) + 1

    try:
        user_classes = build_user_classes_from_plan(
            tasks_data,
            http_adapter_factory=http_adapter_factory,
            on_user_start=_on_user_start,
        )
    except Exception as exc:
        now = datetime.now(timezone.utc)
        _write_json_atomic(
            output_path,
            {
                "success": False,
                "status": "failed",
                "started_at": started_at.isoformat(),
                "completed_at": now.isoformat(),
                "error_code": "WORKER_INVALID_INPUT",
                "error_message": f"Invalid task allocation specification: {exc}",
                "metadata": {},
            },
        )
        return 2

    events = Events()

    outcome_lock = threading.Lock()
    recorded_outcomes: List[Dict[str, Any]] = []
    user_errors: List[str] = []
    default_task_id = str(tasks_data[0]["task_id"])
    requested_total_vus = sum(int(getattr(cls, "_testpilot_requested_virtual_users", cls.fixed_count)) for cls in user_classes)

    spawning_completed = {"flag": False}
    spawning_complete_counts: Dict[str, int] = {}
    peak_user_counts: Dict[str, int] = {cls.__name__: 0 for cls in user_classes}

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
            if len(recorded_outcomes) >= max_outcomes:
                return
            recorded_outcomes.append(
                {
                    "task_id": str(ctx.get("task_id") or default_task_id),
                    "test_name": str(ctx.get("test_name") or name)[:150],
                    "status": "passed" if exception is None else "failed",
                    "latency_ms": round(max(0.0, float(response_time)), 3),
                    "http_status_code": status_code,
                    "error_message": str(exception) if exception is not None else None,
                    "expected_value": ctx.get("expected_value"),
                    "actual_value": ctx.get("actual_value"),
                    "executed_at": datetime.now(timezone.utc).isoformat(),
                }
            )

    def _on_user_error(user_instance: Any, exception: BaseException, tb: Any) -> None:
        with outcome_lock:
            user_errors.append(f"{type(exception).__name__}: {exception}")

    events.request.add_listener(_on_request)
    events.user_error.add_listener(_on_user_error)

    env = Environment(
        user_classes=user_classes,
        events=events,
        host=target_base_url,
        reset_stats=True,
        stop_timeout=5.0,
    )
    runner = env.create_local_runner()

    def _snapshot_live_counts() -> Dict[str, int]:
        try:
            current = dict(runner.user_classes_count)
        except Exception:
            return {}
        with user_classes_lock:
            for cls_name, cnt in current.items():
                if int(cnt) > peak_user_counts.get(cls_name, 0):
                    peak_user_counts[cls_name] = int(cnt)
        return current

    def _on_spawning_complete(user_count: int, **_kwargs: Any) -> None:
        current = _snapshot_live_counts()
        with user_classes_lock:
            spawning_completed["flag"] = True
            for cls_name, cnt in current.items():
                spawning_complete_counts[cls_name] = int(cnt)

    events.spawning_complete.add_listener(_on_spawning_complete)

    cancel_requested = {"flag": False}

    def _request_graceful_stop(*_args: Any) -> None:
        cancel_requested["flag"] = True
        _snapshot_live_counts()
        try:
            runner.quit()
        except Exception:
            pass

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _request_graceful_stop)
            except Exception:
                pass

    def _watch_stop_and_duration() -> None:
        deadline = time.monotonic() + duration_seconds
        while True:
            _snapshot_live_counts()
            if stop_flag_path.exists():
                _request_graceful_stop()
                return
            if time.monotonic() >= deadline:
                _snapshot_live_counts()
                try:
                    runner.quit()
                except Exception:
                    pass
                return
            if runner.greenlet is None or len(runner.greenlet) == 0 or runner.state in ("stopped", "missing"):
                return
            gevent.sleep(0.05)

    watcher = None
    try:
        if stop_flag_path.exists():
            cancel_requested["flag"] = True
        else:
            runner.start(user_count=virtual_users, spawn_rate=spawn_rate)
            watcher = gevent.spawn(_watch_stop_and_duration)
            if runner.greenlet is not None:
                runner.greenlet.join()
            if watcher is not None:
                watcher.join(timeout=1.0)
    except Exception as exc:
        now = datetime.now(timezone.utc)
        _write_json_atomic(
            output_path,
            {
                "success": False,
                "status": "failed",
                "started_at": started_at.isoformat(),
                "completed_at": now.isoformat(),
                "error_code": "WORKER_RUNTIME_ERROR",
                "error_message": f"{type(exc).__name__}: {exc}",
                "metadata": {},
            },
        )
        return 1
    finally:
        if watcher is not None and not watcher.dead:
            watcher.kill(block=False)
        try:
            runner.quit()
        except Exception:
            pass

    completed_at = datetime.now(timezone.utc)
    if completed_at < started_at:
        completed_at = started_at
    actual_duration = max(0.001, time.monotonic() - start_mono)

    was_cancelled = cancel_requested["flag"] or stop_flag_path.exists()
    total_reqs = int(env.stats.total.num_requests)
    failed_reqs = int(env.stats.total.num_failures)

    with user_classes_lock:
        workflow_allocations: List[Dict[str, Any]] = []
        actual_total_spawned = 0
        all_exact = spawning_completed["flag"]
        for user_cls in user_classes:
            cls_name = user_cls.__name__
            req_vu = int(getattr(user_cls, "_testpilot_requested_virtual_users", user_cls.fixed_count))
            actual_vu = (
                int(spawning_complete_counts.get(cls_name, 0))
                if spawning_completed["flag"]
                else int(peak_user_counts.get(cls_name, 0))
            )
            started_vu = int(started_user_counts.get(cls_name, 0))
            exact_match = actual_vu == req_vu
            if not exact_match:
                all_exact = False
            actual_total_spawned += actual_vu
            workflow_allocations.append(
                {
                    "task_id": str(getattr(user_cls, "_testpilot_task_id", "")),
                    "workflow_id": str(getattr(user_cls, "_testpilot_workflow_id", "")),
                    "persona_name": str(getattr(user_cls, "_testpilot_persona_name", "")),
                    "user_class": cls_name,
                    "requested_virtual_users": req_vu,
                    "actual_spawned_virtual_users": actual_vu,
                    "started_virtual_users": started_vu,
                    "exact_match": exact_match,
                }
            )
        allocation_verified = bool(spawning_completed["flag"] and all_exact and actual_total_spawned == requested_total_vus)

    if was_cancelled:
        final_status = "cancelled"
    elif user_errors and total_reqs == 0:
        final_status = "failed"
    elif user_errors:
        final_status = "partial"
    else:
        final_status = "completed"

    metrics = _collect_metrics(env.stats, actual_duration, actual_total_spawned)
    _write_json_atomic(
        output_path,
        {
            "success": final_status != "failed",
            "status": final_status,
            "started_at": started_at.isoformat(),
            "completed_at": completed_at.isoformat(),
            "step_outcomes": recorded_outcomes,
            "metrics": metrics,
            "error_code": "WORKER_USER_ERRORS" if final_status == "failed" else None,
            "error_message": user_errors[0] if (final_status == "failed" and user_errors) else None,
            "metadata": {
                "locust_version": locust.__version__,
                "gevent_patched": True,
                "process_pid": os.getpid(),
                "allocation_mode": "fixed_count",
                "virtual_users": virtual_users,
                "requested_virtual_users": requested_total_vus,
                "actual_spawned_virtual_users": actual_total_spawned,
                "spawning_completed": spawning_completed["flag"],
                "allocation_verified": allocation_verified,
                "workflow_allocations": workflow_allocations,
                "spawn_rate": spawn_rate,
                "configured_duration_seconds": duration_seconds,
                "actual_duration_seconds": round(actual_duration, 3),
                "total_requests": total_reqs,
                "failed_requests": failed_reqs,
                "user_errors_count": len(user_errors),
                "recorded_step_outcomes_count": len(recorded_outcomes),
            },
        },
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="TestPilot AI Isolated Locust Worker")
    parser.add_argument("--input", required=True, help="Path to JSON run plan")
    parser.add_argument("--output", required=True, help="Path to JSON result output")
    parser.add_argument("--stop-flag", required=True, help="Path to graceful stop flag file")
    args = parser.parse_args()
    return run_worker_from_files(Path(args.input), Path(args.output), Path(args.stop_flag))


if __name__ == "__main__":
    raise SystemExit(main())
