"""Focused tests for Phase 3.2 Playwright Process-Isolated Browser Runtime Foundation."""

import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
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
    EngineUnavailableError,
    ExecutionStatus,
    InvalidExecutionConfigError,
    PlaywrightExecutionEngine,
)
from app.execution.playwright_worker import run_worker_from_files


def _chromium_available() -> bool:
    return PlaywrightExecutionEngine().health_check(BrowserType.CHROMIUM).available


def _pw_task(contexts: int = 2) -> EngineTaskSpec:
    return EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=contexts,
        steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
    )


def test_parent_package_import_never_imports_playwright():
    """13. Verify parent execution package, health_check, and validation never import playwright."""
    script = """
import sys, uuid
import app.execution
from app.execution import (
    BrowserAction,
    BrowserStepSpec,
    BrowserType,
    EngineTaskSpec,
    EngineType,
    PlaywrightExecutionEngine,
)

engine = PlaywrightExecutionEngine()
health = engine.health_check(BrowserType.CHROMIUM)
task = EngineTaskSpec(
    workflow_id=uuid.uuid4(),
    engine_type=EngineType.PLAYWRIGHT,
    virtual_users=2,
    steps=[BrowserStepSpec(step_order=1, action=BrowserAction.NAVIGATE, url="/")],
)
engine.validate_configuration("https://authorized-app.example.com", [task], {"browser_type": "chromium"})
assert "playwright" not in sys.modules, f"Unexpected playwright import in parent: {list(sys.modules.keys())}"
print("PARENT_ISOLATION_OK")
"""
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert "PARENT_ISOLATION_OK" in proc.stdout


def test_worker_process_startup_runs_in_distinct_os_pid(tmp_path: Path):
    """1. Verify PlaywrightExecutionEngine runs worker in a separate OS PID cleanly."""
    worker_script = tmp_path / "pid_pw_worker.py"
    worker_script.write_text(
        """
import argparse, json, os
from datetime import datetime, timezone
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--input", required=True)
p.add_argument("--output", required=True)
p.add_argument("--stop-flag", required=True)
args = p.parse_args()
plan = json.loads(Path(args.input).read_text(encoding="utf-8"))
now = datetime.now(timezone.utc).isoformat()
Path(args.output).write_text(json.dumps({
    "success": True,
    "status": "completed",
    "started_at": now,
    "completed_at": now,
    "step_outcomes": [],
    "metrics": [{"metric_name": "browser_contexts_created", "metric_value": float(plan["allocated_contexts"]), "unit": "count", "labels": {"browser_type": "chromium"}}],
    "metadata": {
        "runtime_ready": True,
        "workflow_execution_implemented": False,
        "process_pid": os.getpid(),
        "contexts_created": plan["allocated_contexts"],
        "pages_created": plan["allocated_contexts"],
        "contexts_closed": plan["allocated_contexts"],
        "pages_closed": plan["allocated_contexts"],
        "browser_closed": True,
        "playwright_stopped": True,
    },
}), encoding="utf-8")
""",
        encoding="utf-8",
    )

    engine = PlaywrightExecutionEngine(
        worker_entrypoint=worker_script,
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    res = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[_pw_task(contexts=2)],
        configuration_snapshot={"browser_type": "chromium"},
    )
    assert res.status == ExecutionStatus.COMPLETED
    assert res.metadata["process_pid"] != os.getpid()
    assert res.metadata["contexts_created"] == 2
    assert res.metadata["browser_closed"] is True


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_real_chromium_launch_multiple_isolated_contexts_and_clean_teardown():
    """2, 5, 7. Real Chromium launches once, creates isolated contexts & pages, and closes all resources."""
    engine = PlaywrightExecutionEngine()
    res = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[_pw_task(contexts=3)],
        configuration_snapshot={
            "browser_type": "chromium",
            "headless": True,
            "max_browser_contexts": 5,
            "navigation_timeout_ms": 30000,
            "action_timeout_ms": 10000,
            "execute_workflow_steps": False,
        },
    )

    assert res.status == ExecutionStatus.COMPLETED
    assert res.metadata["runtime_ready"] is True
    assert res.metadata["workflow_execution_implemented"] is True
    assert res.metadata["browser_type"] == "chromium"
    assert res.metadata["headless"] is True
    assert res.metadata["process_pid"] != os.getpid()
    assert res.metadata["browser_process_count"] == 1
    assert res.metadata["contexts_created"] == 3
    assert res.metadata["pages_created"] == 3
    assert res.metadata["contexts_closed"] == 3
    assert res.metadata["pages_closed"] == 3
    assert res.metadata["browser_closed"] is True
    assert res.metadata["playwright_stopped"] is True
    assert res.metadata["isolated_contexts_per_run"] is True
    assert engine.active_run_ids() == []


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_real_chromium_context_cookie_and_storage_isolation():
    """3 (Isolation). Verify cookies, localStorage, sessionStorage, and sessions are not shared across contexts or runs."""
    script = """
import json
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx_a = browser.new_context()
    ctx_b = browser.new_context()

    # Cookie isolation (no network needed)
    ctx_a.add_cookies([{"name": "session_id", "value": "secret-a", "url": "https://isolation.invalid/"}])
    assert any(c["name"] == "session_id" for c in ctx_a.cookies())
    assert ctx_b.cookies() == [], f"Cookie leaked across contexts: {ctx_b.cookies()}"

    # localStorage & sessionStorage isolation using offline fulfilled route (zero external traffic)
    page_a = ctx_a.new_page()
    page_b = ctx_b.new_page()
    for page in (page_a, page_b):
        page.route("https://isolation.invalid/*", lambda route: route.fulfill(
            status=200, content_type="text/html", body="<!doctype html><html><body>ok</body></html>"
        ))

    page_a.goto("https://isolation.invalid/app")
    page_a.evaluate("() => { localStorage.setItem('k', 'valA'); sessionStorage.setItem('s', 'sessA'); }")

    page_b.goto("https://isolation.invalid/app")
    b_local = page_b.evaluate("() => localStorage.getItem('k')")
    b_session = page_b.evaluate("() => sessionStorage.getItem('s')")
    assert b_local is None, f"localStorage leaked: {b_local}"
    assert b_session is None, f"sessionStorage leaked: {b_session}"

    page_a.close()
    page_b.close()
    ctx_a.close()
    ctx_b.close()

    # Separate simulated run context must also start completely clean
    ctx_run2 = browser.new_context()
    assert ctx_run2.cookies() == []
    ctx_run2.close()
    browser.close()
print("ISOLATION_VERIFIED")
"""
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert "ISOLATION_VERIFIED" in proc.stdout


def test_missing_browser_binary_detection_and_rejection(tmp_path: Path):
    """3. Distinguish missing browser binary from missing package without exposing local paths."""
    engine = PlaywrightExecutionEngine(
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False}
    )

    ff_health = engine.health_check(BrowserType.FIREFOX)
    assert ff_health.available is False
    assert ff_health.details["error_code"] == "BROWSER_BINARY_MISSING"
    assert "firefox" in ff_health.details["reason"].lower()

    with pytest.raises(EngineUnavailableError) as exc_info:
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[_pw_task(contexts=1)],
            configuration_snapshot={"browser_type": "firefox"},
        )
    assert exc_info.value.error_code == "BROWSER_BINARY_MISSING"
    assert "playwright install firefox" in exc_info.value.message.lower()

    # Also test worker-side missing executable_path handling directly
    inp = tmp_path / "in.json"
    out = tmp_path / "out.json"
    flg = tmp_path / "stop.flag"
    inp.write_text(
        json.dumps(
            {
                "browser_type": "webkit",
                "headless": True,
                "allocated_contexts": 1,
                "max_browser_contexts": 5,
            }
        ),
        encoding="utf-8",
    )

    class _FakePW:
        class webkit:
            executable_path = str(tmp_path / "missing_secret_path" / "webkit_bin")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    rc = run_worker_from_files(inp, out, flg, playwright_cm_factory=lambda: _FakePW())
    assert rc == 1
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["error_code"] == "BROWSER_BINARY_MISSING"
    assert "missing_secret_path" not in payload["error_message"]


def test_invalid_browser_configuration_rejected_before_worker_spawn():
    """4. Invalid configurations (runtime_hold_seconds, context overflow, bad browser) raise before launch."""
    engine = PlaywrightExecutionEngine(
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False}
    )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration(
            "https://authorized-app.example.com",
            [_pw_task(contexts=1)],
            {"browser_type": "chromium", "runtime_hold_seconds": 999},
        )
    with pytest.raises(InvalidExecutionConfigError):
        engine.validate_configuration(
            "https://authorized-app.example.com",
            [_pw_task(contexts=6)],
            {"browser_type": "chromium", "max_browser_contexts": 5},
        )


def test_context_creation_failure_closes_prior_contexts_and_browser(tmp_path: Path):
    """6. Failure creating context N reports CONTEXT_CREATION_FAILED and cleans up prior contexts/pages."""
    inp = tmp_path / "in.json"
    out = tmp_path / "out.json"
    flg = tmp_path / "stop.flag"
    inp.write_text(
        json.dumps(
            {
                "browser_type": "chromium",
                "headless": True,
                "allocated_contexts": 3,
                "max_browser_contexts": 5,
            }
        ),
        encoding="utf-8",
    )

    class _FakePage:
        def __init__(self):
            self.closed = False

        def set_default_navigation_timeout(self, _v):
            pass

        def set_default_timeout(self, _v):
            pass

        def close(self):
            self.closed = True

    class _FakeContext:
        def __init__(self):
            self.closed = False

        def new_page(self):
            return _FakePage()

        def close(self):
            self.closed = True

    class _FakeBrowser:
        def __init__(self):
            self.count = 0
            self.closed = False

        def new_context(self):
            self.count += 1
            if self.count == 2:
                raise RuntimeError("Simulated context allocation failure")
            return _FakeContext()

        def close(self):
            self.closed = True

    fake_browser = _FakeBrowser()

    class _FakeLauncher:
        executable_path = ""

        def launch(self, **_kw):
            return fake_browser

    class _FakePW:
        chromium = _FakeLauncher()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    rc = run_worker_from_files(inp, out, flg, playwright_cm_factory=lambda: _FakePW())
    assert rc == 1
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["success"] is False
    assert payload["error_code"] == "CONTEXT_CREATION_FAILED"
    assert payload["metadata"]["contexts_created"] == 1
    assert payload["metadata"]["contexts_closed"] == 1
    assert payload["metadata"]["pages_closed"] == 1
    assert payload["metadata"]["browser_closed"] is True
    assert payload["metadata"]["playwright_stopped"] is True
    assert fake_browser.closed is True


def test_unexpected_worker_termination_detected(tmp_path: Path):
    """8. Unexpected child exit without JSON output raises PLAYWRIGHT_WORKER_CRASHED."""
    crash_worker = tmp_path / "crash_pw_worker.py"
    crash_worker.write_text("import os\nos._exit(137)\n", encoding="utf-8")

    engine = PlaywrightExecutionEngine(
        worker_entrypoint=crash_worker,
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    with pytest.raises(EngineExecutionFailedError) as exc_info:
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[_pw_task(contexts=1)],
            configuration_snapshot={"browser_type": "chromium"},
        )
    assert exc_info.value.error_code == "PLAYWRIGHT_WORKER_CRASHED"
    assert engine.active_run_ids() == []


def test_startup_timeout_kills_hung_worker(tmp_path: Path):
    """9. Exceeding startup_timeout_seconds kills the worker and raises PLAYWRIGHT_STARTUP_TIMEOUT."""
    hung_worker = tmp_path / "hung_pw_worker.py"
    hung_worker.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")

    engine = PlaywrightExecutionEngine(
        worker_entrypoint=hung_worker,
        startup_timeout_seconds=0.4,
        grace_period_seconds=0.3,
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    with pytest.raises(EngineExecutionFailedError) as exc_info:
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[_pw_task(contexts=1)],
            configuration_snapshot={"browser_type": "chromium"},
        )
    assert exc_info.value.error_code == "PLAYWRIGHT_STARTUP_TIMEOUT"
    assert engine.active_run_ids() == []


def test_graceful_cancellation_of_playwright_worker(tmp_path: Path):
    """10. Graceful cancel writes stop.flag and yields CANCELLED without forced termination."""
    graceful_worker = tmp_path / "graceful_pw_worker.py"
    graceful_worker.write_text(
        """
import argparse, json, os, time
from datetime import datetime, timezone
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--input", required=True)
p.add_argument("--output", required=True)
p.add_argument("--stop-flag", required=True)
args = p.parse_args()

started = datetime.now(timezone.utc).isoformat()
flag = Path(args.stop_flag)
for _ in range(200):
    if flag.exists():
        break
    time.sleep(0.05)

Path(args.output).write_text(json.dumps({
    "success": True,
    "status": "cancelled" if flag.exists() else "completed",
    "started_at": started,
    "completed_at": datetime.now(timezone.utc).isoformat(),
    "step_outcomes": [],
    "metrics": [],
    "metadata": {
        "runtime_ready": False,
        "process_pid": os.getpid(),
        "contexts_created": 2,
        "contexts_closed": 2,
        "browser_closed": True,
    },
}), encoding="utf-8")
""",
        encoding="utf-8",
    )

    engine = PlaywrightExecutionEngine(
        worker_entrypoint=graceful_worker,
        grace_period_seconds=5.0,
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    run_id = uuid.uuid4()
    cancelled = {"ok": False}

    def _cancel():
        for _ in range(200):
            if run_id in engine.active_run_ids():
                time.sleep(0.2)
                cancelled["ok"] = engine.cancel(run_id)
                return
            time.sleep(0.05)

    t = threading.Thread(target=_cancel, daemon=True)
    t.start()
    res = engine.execute(
        test_run_id=run_id,
        target_base_url="https://authorized-app.example.com",
        tasks=[_pw_task(contexts=2)],
        configuration_snapshot={"browser_type": "chromium", "runtime_hold_seconds": 10},
    )
    t.join(timeout=3.0)

    assert cancelled["ok"] is True
    assert res.status == ExecutionStatus.CANCELLED
    assert res.metadata["forced_termination"] is False
    assert res.metadata["contexts_closed"] == 2
    assert res.metadata["browser_closed"] is True
    assert engine.active_run_ids() == []


def test_forced_termination_when_graceful_cancel_is_ignored(tmp_path: Path):
    """11. Force-kills stubborn worker after grace_period_seconds expires."""
    stubborn_worker = tmp_path / "stubborn_pw_worker.py"
    stubborn_worker.write_text(
        "import signal, time\nsignal.signal(signal.SIGTERM, lambda *a: None)\ntime.sleep(30)\n",
        encoding="utf-8",
    )

    engine = PlaywrightExecutionEngine(
        worker_entrypoint=stubborn_worker,
        grace_period_seconds=0.4,
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    run_id = uuid.uuid4()
    finished = threading.Event()
    cancelled = {"ok": False}

    def _cancel():
        while not finished.is_set():
            if run_id in engine.active_run_ids():
                cancelled["ok"] = engine.cancel(run_id)
                return
            time.sleep(0.05)

    t = threading.Thread(target=_cancel, daemon=True)
    t.start()
    try:
        res = engine.execute(
            test_run_id=run_id,
            target_base_url="https://authorized-app.example.com",
            tasks=[_pw_task(contexts=1)],
            configuration_snapshot={"browser_type": "chromium"},
        )
    finally:
        finished.set()
        t.join(timeout=3.0)

    assert cancelled["ok"] is True
    assert res.status == ExecutionStatus.CANCELLED
    assert res.metadata["forced_termination"] is True
    assert engine.active_run_ids() == []


def test_independent_cancellation_of_multiple_browser_runs(tmp_path: Path):
    """12. Cancelling one active browser run does not affect another concurrent run."""
    concurrent_worker = tmp_path / "concurrent_pw_worker.py"
    concurrent_worker.write_text(
        """
import argparse, json, os, time
from datetime import datetime, timezone
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--input", required=True)
p.add_argument("--output", required=True)
p.add_argument("--stop-flag", required=True)
args = p.parse_args()

plan = json.loads(Path(args.input).read_text(encoding="utf-8"))
hold = float(plan.get("runtime_hold_seconds", 0.5))
started = datetime.now(timezone.utc).isoformat()
flag = Path(args.stop_flag)
deadline = time.monotonic() + hold
while time.monotonic() < deadline:
    if flag.exists():
        break
    time.sleep(0.05)

Path(args.output).write_text(json.dumps({
    "success": True,
    "status": "cancelled" if flag.exists() else "completed",
    "started_at": started,
    "completed_at": datetime.now(timezone.utc).isoformat(),
    "step_outcomes": [],
    "metrics": [],
    "metadata": {
        "runtime_ready": not flag.exists(),
        "process_pid": os.getpid(),
        "contexts_created": plan["allocated_contexts"],
        "contexts_closed": plan["allocated_contexts"],
        "browser_closed": True,
    },
}), encoding="utf-8")
""",
        encoding="utf-8",
    )

    engine = PlaywrightExecutionEngine(
        worker_entrypoint=concurrent_worker,
        grace_period_seconds=5.0,
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    run_a = uuid.uuid4()
    run_b = uuid.uuid4()

    def _run(run_id: uuid.UUID, hold_s: float):
        return engine.execute(
            test_run_id=run_id,
            target_base_url="https://authorized-app.example.com",
            tasks=[_pw_task(contexts=2)],
            configuration_snapshot={"browser_type": "chromium", "runtime_hold_seconds": hold_s},
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        fut_a = pool.submit(_run, run_a, 10.0)
        fut_b = pool.submit(_run, run_b, 0.4)

        for _ in range(200):
            if run_a in engine.active_run_ids():
                break
            time.sleep(0.05)
        assert run_a in engine.active_run_ids()
        assert engine.cancel(run_a) is True

        res_a = fut_a.result(timeout=15)
        res_b = fut_b.result(timeout=15)

    assert res_a.status == ExecutionStatus.CANCELLED
    assert res_b.status == ExecutionStatus.COMPLETED
    assert res_a.metadata["process_pid"] != res_b.metadata["process_pid"]
    assert engine.active_run_ids() == []
