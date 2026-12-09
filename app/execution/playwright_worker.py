"""Dedicated OS child-process worker for Playwright browser runtime management (Phase 3.2).

Runs Playwright in a separate process, launches a single browser instance, creates
isolated BrowserContexts and Pages, performs clean teardown, and communicates
strictly via atomic JSON files (no pickle, eval, or exec).
"""

import argparse
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import signal
import threading
import time
from typing import Any, Callable, Dict, List, Optional


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    tmp_path = path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, default=str), encoding="utf-8")
    os.replace(tmp_path, path)


def _sanitize_error_message(exc: BaseException) -> str:
    """Return a concise exception summary without filesystem path leakage."""
    raw = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
    # Strip Windows/POSIX home paths if present in Playwright stderr excerpts
    cleaned = raw.split("Executable doesn't exist")[0].strip() if "Executable doesn't exist" in raw else raw
    if not cleaned:
        cleaned = type(exc).__name__
    return f"{type(exc).__name__}: {cleaned[:300]}"


def _default_playwright_context_manager():
    from playwright.sync_api import sync_playwright

    return sync_playwright()


def run_worker_from_files(
    input_path: Path,
    output_path: Path,
    stop_flag_path: Path,
    playwright_cm_factory: Optional[Callable[[], Any]] = None,
) -> int:
    """Execute Playwright browser & context lifecycle in this isolated OS process."""
    started_at = datetime.now(timezone.utc)
    start_mono = time.monotonic()

    try:
        plan_data = json.loads(input_path.read_text(encoding="utf-8"))
        browser_type = str(plan_data.get("browser_type") or "chromium").strip().lower()
        if browser_type not in {"chromium", "firefox", "webkit"}:
            raise ValueError(f"Unsupported browser_type '{browser_type}'.")
        headless = bool(plan_data.get("headless", True))
        nav_timeout_ms = int(plan_data.get("navigation_timeout_ms", 30000))
        action_timeout_ms = int(plan_data.get("action_timeout_ms", 10000))
        allocated_contexts = int(plan_data["allocated_contexts"])
        max_contexts = int(plan_data.get("max_browser_contexts", 20))
        runtime_hold_seconds = max(0.0, float(plan_data.get("runtime_hold_seconds", 0.0)))
        if allocated_contexts < 1 or allocated_contexts > max_contexts:
            raise ValueError(f"allocated_contexts ({allocated_contexts}) out of bounds (1..{max_contexts}).")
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
                "error_message": f"Invalid Playwright worker JSON input: {type(exc).__name__}",
                "metadata": {"process_pid": os.getpid()},
            },
        )
        return 2

    if stop_flag_path.exists():
        now = datetime.now(timezone.utc)
        _write_json_atomic(
            output_path,
            {
                "success": True,
                "status": "cancelled",
                "started_at": started_at.isoformat(),
                "completed_at": max(started_at, now).isoformat(),
                "step_outcomes": [],
                "metrics": [],
                "error_code": None,
                "error_message": None,
                "metadata": {
                    "runtime_ready": False,
                    "workflow_execution_implemented": False,
                    "browser_type": browser_type,
                    "headless": headless,
                    "process_pid": os.getpid(),
                    "contexts_created": 0,
                    "pages_created": 0,
                    "contexts_closed": 0,
                    "pages_closed": 0,
                    "browser_closed": True,
                    "playwright_stopped": True,
                    "isolated_contexts_per_run": True,
                },
            },
        )
        return 0

    if playwright_cm_factory is None and importlib.util.find_spec("playwright") is None:
        now = datetime.now(timezone.utc)
        _write_json_atomic(
            output_path,
            {
                "success": False,
                "status": "failed",
                "started_at": started_at.isoformat(),
                "completed_at": max(started_at, now).isoformat(),
                "error_code": "PLAYWRIGHT_PACKAGE_MISSING",
                "error_message": "Python package 'playwright' is not installed in worker environment.",
                "metadata": {"process_pid": os.getpid(), "browser_type": browser_type},
            },
        )
        return 3

    cancel_requested = threading.Event()

    def _on_signal(*_args: Any) -> None:
        cancel_requested.set()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except Exception:
                pass

    factory = playwright_cm_factory or _default_playwright_context_manager

    pw_cm = None
    pw = None
    browser = None
    contexts: List[Any] = []
    pages: List[Any] = []

    contexts_closed = 0
    pages_closed = 0
    browser_closed = False
    playwright_stopped = False

    error_code: Optional[str] = None
    error_message: Optional[str] = None
    playwright_version: Optional[str] = None

    try:
        try:
            import importlib.metadata

            playwright_version = importlib.metadata.version("playwright")
        except Exception:
            playwright_version = None

        pw_cm = factory()
        pw = pw_cm.__enter__()

        browser_launcher = getattr(pw, browser_type, None)
        if browser_launcher is None:
            error_code = "BROWSER_LAUNCH_FAILED"
            error_message = f"Unsupported Playwright browser launcher '{browser_type}'."
        else:
            exe_path = getattr(browser_launcher, "executable_path", None)
            if isinstance(exe_path, str) and exe_path and not Path(exe_path).is_file():
                error_code = "BROWSER_BINARY_MISSING"
                error_message = (
                    f"Selected Playwright browser binary '{browser_type}' is not installed. "
                    f"Run: python -m playwright install {browser_type}"
                )
            else:
                try:
                    browser = browser_launcher.launch(headless=headless, timeout=float(nav_timeout_ms))
                except Exception as exc:
                    error_code = "BROWSER_LAUNCH_FAILED"
                    error_message = f"Failed to launch Playwright '{browser_type}' browser: {_sanitize_error_message(exc)}"

        if error_code is None and browser is not None:
            for idx in range(allocated_contexts):
                if cancel_requested.is_set() or stop_flag_path.exists():
                    cancel_requested.set()
                    break
                try:
                    # Explicit fresh context with zero shared storage/cookies across runs or contexts
                    ctx = browser.new_context()
                    contexts.append(ctx)
                    page = ctx.new_page()
                    page.set_default_navigation_timeout(float(nav_timeout_ms))
                    page.set_default_timeout(float(action_timeout_ms))
                    pages.append(page)
                except Exception as exc:
                    error_code = "CONTEXT_CREATION_FAILED"
                    error_message = (
                        f"Failed to create isolated browser context {idx + 1} of {allocated_contexts}: "
                        f"{_sanitize_error_message(exc)}"
                    )
                    break

        if error_code is None and not cancel_requested.is_set() and runtime_hold_seconds > 0:
            hold_deadline = time.monotonic() + runtime_hold_seconds
            while time.monotonic() < hold_deadline:
                if cancel_requested.is_set() or stop_flag_path.exists():
                    cancel_requested.set()
                    break
                time.sleep(0.05)

    except Exception as exc:
        if error_code is None:
            error_code = "WORKER_RUNTIME_ERROR"
            error_message = _sanitize_error_message(exc)
    finally:
        for page in reversed(pages):
            try:
                page.close()
                pages_closed += 1
            except Exception:
                pass
        for ctx in reversed(contexts):
            try:
                ctx.close()
                contexts_closed += 1
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
                browser_closed = True
            except Exception:
                pass
        if pw_cm is not None:
            try:
                pw_cm.__exit__(None, None, None)
                playwright_stopped = True
            except Exception:
                pass

    completed_at = datetime.now(timezone.utc)
    if completed_at < started_at:
        completed_at = started_at
    duration_ms = round(max(0.1, (time.monotonic() - start_mono) * 1000.0), 3)

    was_cancelled = cancel_requested.is_set() or stop_flag_path.exists()
    if error_code is not None and not was_cancelled:
        _write_json_atomic(
            output_path,
            {
                "success": False,
                "status": "failed",
                "started_at": started_at.isoformat(),
                "completed_at": completed_at.isoformat(),
                "error_code": error_code,
                "error_message": error_message,
                "metadata": {
                    "runtime_ready": False,
                    "workflow_execution_implemented": False,
                    "playwright_version": playwright_version,
                    "browser_type": browser_type,
                    "headless": headless,
                    "process_pid": os.getpid(),
                    "browser_process_count": 1 if browser is not None else 0,
                    "contexts_created": len(contexts),
                    "pages_created": len(pages),
                    "contexts_closed": contexts_closed,
                    "pages_closed": pages_closed,
                    "browser_closed": browser_closed,
                    "playwright_stopped": playwright_stopped,
                    "isolated_contexts_per_run": True,
                },
            },
        )
        return 1

    final_status = "cancelled" if was_cancelled else "completed"
    metrics = [
        {
            "metric_name": "browser_contexts_created",
            "metric_value": float(len(contexts)),
            "unit": "count",
            "labels": {"browser_type": browser_type},
        },
        {
            "metric_name": "browser_pages_created",
            "metric_value": float(len(pages)),
            "unit": "count",
            "labels": {"browser_type": browser_type},
        },
        {
            "metric_name": "runtime_duration_ms",
            "metric_value": duration_ms,
            "unit": "ms",
            "labels": {"browser_type": browser_type},
        },
    ]

    _write_json_atomic(
        output_path,
        {
            "success": True,
            "status": final_status,
            "started_at": started_at.isoformat(),
            "completed_at": completed_at.isoformat(),
            "step_outcomes": [],
            "metrics": metrics,
            "error_code": None,
            "error_message": None,
            "metadata": {
                "runtime_ready": not was_cancelled,
                "workflow_execution_implemented": False,
                "playwright_version": playwright_version,
                "browser_type": browser_type,
                "headless": headless,
                "process_pid": os.getpid(),
                "browser_process_count": 1 if browser is not None else 0,
                "contexts_created": len(contexts),
                "pages_created": len(pages),
                "contexts_closed": contexts_closed,
                "pages_closed": pages_closed,
                "browser_closed": browser_closed,
                "playwright_stopped": playwright_stopped,
                "isolated_contexts_per_run": True,
                "runtime_duration_ms": duration_ms,
            },
        },
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="TestPilot AI Isolated Playwright Runtime Worker")
    parser.add_argument("--input", required=True, help="Path to JSON runtime configuration")
    parser.add_argument("--output", required=True, help="Path to JSON runtime output")
    parser.add_argument("--stop-flag", required=True, help="Path to graceful stop flag file")
    args = parser.parse_args()
    return run_worker_from_files(Path(args.input), Path(args.output), Path(args.stop_flag))


if __name__ == "__main__":
    raise SystemExit(main())
