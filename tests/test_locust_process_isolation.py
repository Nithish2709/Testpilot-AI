"""Phase 2.2 tests: Process isolation, IPC error/crash handling, timeout, forced kill, and multi-run isolation."""

import concurrent.futures
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid
import pytest
from app.execution import (
    EngineExecutionFailedError,
    EngineTaskSpec,
    EngineType,
    ExecutionStatus,
    LocustExecutionEngine,
    WorkflowStepSpec,
)

HARNESS_PATH = Path(__file__).resolve().with_name("locust_test_harness.py")
REAL_WORKER_PATH = Path(__file__).resolve().parent.parent / "app" / "execution" / "locust_worker.py"


def _basic_task(action: str = "ping") -> EngineTaskSpec:
    return EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.LOCUST,
        virtual_users=2,
        steps=[WorkflowStepSpec(step_order=1, action=action, method="GET", target="/ping")],
    )


def test_parent_package_import_does_not_import_locust_or_gevent():
    """9. Importing app.execution & app.main in a clean process must never import locust or gevent."""
    probe = """
import sys
import app.execution
from app.execution import LocustExecutionEngine
from app.main import app
assert "locust" not in sys.modules, "locust should not be imported in parent!"
assert "gevent" not in sys.modules, "gevent should not be imported in parent!"
engine = LocustExecutionEngine()
health = engine.health_check()
assert health.available is True
assert "locust" not in sys.modules, "health_check must not import locust!"
assert "gevent" not in sys.modules, "health_check must not import gevent!"
print("ISOLATION_VERIFIED")
"""
    proc = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert "ISOLATION_VERIFIED" in proc.stdout


def test_worker_process_startup_runs_in_distinct_os_pid():
    """1 & 2. Child process executes in a separate PID with gevent monkey-patching active."""
    engine = LocustExecutionEngine(worker_entrypoint=HARNESS_PATH)
    result = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        tasks=[_basic_task()],
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 1, "spawn_rate": 2},
    )
    assert result.status == ExecutionStatus.COMPLETED
    assert result.metadata["gevent_patched"] is True
    assert result.metadata["process_pid"] != os.getpid()
    assert engine.active_run_ids() == []


def test_structured_worker_error_propagates_cleanly(tmp_path: Path):
    """3. Structured JSON error returned by worker maps to EngineExecutionFailedError."""
    bad_worker = tmp_path / "structured_error_worker.py"
    bad_worker.write_text(
        """
import argparse, json
from pathlib import Path
from datetime import datetime, timezone

p = argparse.ArgumentParser()
p.add_argument("--input", required=True)
p.add_argument("--output", required=True)
p.add_argument("--stop-flag", required=True)
args = p.parse_args()
now = datetime.now(timezone.utc).isoformat()
Path(args.output).write_text(json.dumps({
    "success": False,
    "status": "failed",
    "started_at": now,
    "completed_at": now,
    "error_code": "SIMULATED_STRUCTURED_FAILURE",
    "error_message": "Simulated initialization failure inside child worker"
}), encoding="utf-8")
raise SystemExit(1)
""",
        encoding="utf-8",
    )

    engine = LocustExecutionEngine(worker_entrypoint=bad_worker)
    with pytest.raises(EngineExecutionFailedError) as exc_info:
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[_basic_task()],
            configuration_snapshot={"virtual_users": 2, "duration_seconds": 1},
        )
    assert exc_info.value.error_code == "SIMULATED_STRUCTURED_FAILURE"
    assert "Simulated initialization failure" in exc_info.value.message
    assert engine.active_run_ids() == []


def test_unexpected_worker_termination_detected(tmp_path: Path):
    """4. Sudden child crash without output.json raises WORKER_CRASHED."""
    crash_worker = tmp_path / "crash_worker.py"
    crash_worker.write_text("import os; os._exit(42)\n", encoding="utf-8")

    engine = LocustExecutionEngine(worker_entrypoint=crash_worker)
    with pytest.raises(EngineExecutionFailedError) as exc_info:
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[_basic_task()],
            configuration_snapshot={"virtual_users": 2, "duration_seconds": 1},
        )
    assert exc_info.value.error_code == "WORKER_CRASHED"
    assert "42" in exc_info.value.message
    assert engine.active_run_ids() == []


def test_execution_timeout_kills_hung_worker(tmp_path: Path):
    """5. Parent enforces execution timeout and cleans up a hung worker."""
    hung_worker = tmp_path / "hung_worker.py"
    hung_worker.write_text(
        """
import time, signal
# Ignore SIGTERM and loop past timeout
for s in ("SIGTERM", "SIGINT"):
    if hasattr(signal, s):
        try: signal.signal(getattr(signal, s), signal.SIG_IGN)
        except Exception: pass
while True:
    time.sleep(0.2)
""",
        encoding="utf-8",
    )

    engine = LocustExecutionEngine(
        worker_entrypoint=hung_worker,
        grace_period_seconds=0.3,
        execution_timeout_buffer_seconds=0.3,
        poll_interval_seconds=0.05,
    )
    with pytest.raises(EngineExecutionFailedError) as exc_info:
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[_basic_task()],
            configuration_snapshot={"virtual_users": 2, "duration_seconds": 1},
        )
    assert exc_info.value.error_code == "LOCUST_EXECUTION_TIMEOUT"
    assert engine.active_run_ids() == []


def test_forced_termination_when_graceful_cancel_is_ignored(tmp_path: Path):
    """7. When a worker ignores graceful stop.flag/SIGTERM, parent forcefully terminates after grace period."""
    stubborn_worker = tmp_path / "stubborn_worker.py"
    stubborn_worker.write_text(
        """
import time, signal
for s in ("SIGTERM", "SIGINT"):
    if hasattr(signal, s):
        try: signal.signal(getattr(signal, s), signal.SIG_IGN)
        except Exception: pass
while True:
    time.sleep(0.2)
""",
        encoding="utf-8",
    )

    engine = LocustExecutionEngine(
        worker_entrypoint=stubborn_worker,
        grace_period_seconds=0.4,
        execution_timeout_buffer_seconds=10.0,
        poll_interval_seconds=0.05,
    )
    run_id = uuid.uuid4()

    def _trigger_cancel():
        for _ in range(60):
            if run_id in engine.active_run_ids():
                break
            time.sleep(0.05)
        engine.cancel(run_id)

    t = threading.Thread(target=_trigger_cancel, daemon=True)
    t.start()
    result = engine.execute(
        test_run_id=run_id,
        target_base_url="https://authorized-app.example.com",
        tasks=[_basic_task()],
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 5},
    )
    t.join(timeout=2.0)

    assert result.status == ExecutionStatus.CANCELLED
    assert result.metadata["forced_termination"] is True
    assert engine.active_run_ids() == []


def test_independent_concurrent_runs_and_selective_cancellation():
    """8. Multiple concurrent runs are tracked independently; cancelling one does not affect the other."""
    engine = LocustExecutionEngine(worker_entrypoint=HARNESS_PATH, grace_period_seconds=8.0)
    run_a = uuid.uuid4()
    run_b = uuid.uuid4()

    def _run(run_id: uuid.UUID, duration: int):
        return engine.execute(
            test_run_id=run_id,
            target_base_url="https://authorized-app.example.com",
            tasks=[_basic_task()],
            configuration_snapshot={"virtual_users": 2, "duration_seconds": duration, "spawn_rate": 2},
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        fut_a = pool.submit(_run, run_a, 8)
        fut_b = pool.submit(_run, run_b, 1)

        # Wait until run_a is actively registered, then cancel ONLY run_a
        for _ in range(200):
            if run_a in engine.active_run_ids():
                break
            time.sleep(0.05)
        assert run_a in engine.active_run_ids()
        assert engine.cancel(run_a) is True

        res_a = fut_a.result(timeout=20)
        res_b = fut_b.result(timeout=20)

    assert res_a.status == ExecutionStatus.CANCELLED
    assert res_b.status == ExecutionStatus.COMPLETED
    assert res_a.metadata["process_pid"] != res_b.metadata["process_pid"]
    assert engine.active_run_ids() == []


def test_real_locust_worker_cli_invalid_json_returns_structured_error(tmp_path: Path):
    """Verify real app/execution/locust_worker.py starts cleanly and rejects bad input JSON structurally."""
    bad_input = tmp_path / "bad.json"
    bad_input.write_text("{not-json", encoding="utf-8")
    out_file = tmp_path / "out.json"
    stop_flag = tmp_path / "stop.flag"

    proc = subprocess.run(
        [
            sys.executable,
            str(REAL_WORKER_PATH),
            "--input",
            str(bad_input),
            "--output",
            str(out_file),
            "--stop-flag",
            str(stop_flag),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2
    assert out_file.is_file()
    assert "WORKER_INVALID_INPUT" in out_file.read_text(encoding="utf-8")
