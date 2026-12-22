"""Phase 4.16: Reproducible offline capacity & sustained execution benchmarks.

Strictly uses local offline harnesses (tests/locust_test_harness.py and
tests/playwright_test_harness.py). Sends ZERO traffic to external or public targets.
"""

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.execution.contracts import (
    BrowserAction,
    BrowserScreenshotConfig,
    BrowserStepSpec,
    EngineTaskSpec,
    EngineType,
    LocatorStrategy,
    TextMatchMode,
    WorkflowStepSpec,
)
from app.execution.locust_engine import LocustExecutionEngine
from app.execution.playwright_engine import PlaywrightExecutionEngine

LOCUST_HARNESS = REPO_ROOT / "tests" / "locust_test_harness.py"
PLAYWRIGHT_HARNESS = REPO_ROOT / "tests" / "playwright_test_harness.py"
TARGET_URL = "https://authorized-app.example.com"


def _run_locust_tier(vus: int, duration_s: int = 3) -> dict:
    engine = LocustExecutionEngine(worker_entrypoint=LOCUST_HARNESS)
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.LOCUST,
        virtual_users=vus,
        steps=[
            WorkflowStepSpec(
                step_order=1,
                action="http_request",
                method="GET",
                target="/api/bench",
                assertions=[{"type": "status_code", "expected": 200}],
            )
        ],
    )
    snap = {"virtual_users": vus, "duration_seconds": duration_s, "ramp_up_seconds": 0}
    t0 = time.perf_counter()
    res = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url=TARGET_URL,
        tasks=[task],
        configuration_snapshot=snap,
    )
    wall_s = round(time.perf_counter() - t0, 3)
    metrics = {m.metric_name: m.metric_value for m in res.metrics}
    return {
        "virtual_users": vus,
        "duration_seconds": duration_s,
        "wall_seconds": wall_s,
        "status": res.status.value,
        "total_requests": metrics.get("total_requests"),
        "failed_requests": metrics.get("failed_requests"),
        "rps": metrics.get("throughput") or metrics.get("requests_per_second"),
        "avg_ms": metrics.get("avg_response_time"),
        "min_ms": metrics.get("min_response_time"),
        "max_ms": metrics.get("max_response_time"),
        "error_rate": metrics.get("error_rate") or metrics.get("failure_rate"),
        "spawned_users": (res.metadata or {}).get("total_spawned_users"),
    }


def _run_playwright_bench(contexts: int, tmp_root: Path) -> dict:
    ev_dir = tmp_root / f"pw_ctx_{contexts}"
    engine = PlaywrightExecutionEngine(worker_entrypoint=PLAYWRIGHT_HARNESS, evidence_root_dir=ev_dir)
    if not engine.health_check().available:
        return {"contexts": contexts, "status": "skipped", "reason": "Chromium unavailable"}

    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=contexts,
        steps=[
            BrowserStepSpec(step_id="nav", step_order=1, action=BrowserAction.NAVIGATE, url="/"),
            BrowserStepSpec(
                step_id="fill",
                step_order=2,
                action=BrowserAction.FILL,
                locator_strategy=LocatorStrategy.LABEL,
                locator_value="Work Email",
                input_value="bench@example.com",
            ),
            BrowserStepSpec(
                step_id="click",
                step_order=3,
                action=BrowserAction.CLICK,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#submit-btn",
            ),
            BrowserStepSpec(
                step_id="assert",
                step_order=4,
                action=BrowserAction.ASSERT_TEXT,
                locator_strategy=LocatorStrategy.TEST_ID,
                locator_value="status-banner",
                expected_value="Preferences Saved",
                match_mode=TextMatchMode.EXACT,
            ),
            BrowserStepSpec(
                step_id="shot",
                step_order=5,
                action=BrowserAction.SCREENSHOT,
                screenshot=BrowserScreenshotConfig(full_page=False),
            ),
        ],
    )
    snap = {"virtual_users": contexts, "duration_seconds": 30, "ramp_up_seconds": 0, "browser_contexts": contexts}
    t0 = time.perf_counter()
    res = engine.execute(
        test_run_id=uuid.uuid4(),
        target_base_url=TARGET_URL,
        tasks=[task],
        configuration_snapshot=snap,
    )
    wall_s = round(time.perf_counter() - t0, 3)
    return {
        "contexts": contexts,
        "status": res.status.value,
        "wall_seconds": wall_s,
        "steps_executed": len(res.step_outcomes),
        "evidence_count": len(res.evidence),
        "allocated_contexts": (res.metadata or {}).get("allocated_contexts"),
    }


def main() -> int:
    os.environ["TESTPILOT_MOCK_DELAY_S"] = "0.005"
    results = {
        "locust": [],
        "playwright": [],
        "sustained_locust": [],
    }
    for vus in (10, 25, 50, 100, 250):
        results["locust"].append(_run_locust_tier(vus, duration_s=2))

    with tempfile.TemporaryDirectory(prefix="tp_bench_") as tmp:
        tmp_path = Path(tmp)
        for ctx in (1, 3):
            results["playwright"].append(_run_playwright_bench(ctx, tmp_path))

    # Sustained: 3 consecutive 25-VU runs checking consistency & stability
    for i in range(3):
        entry = _run_locust_tier(25, duration_s=2)
        entry["iteration"] = i + 1
        results["sustained_locust"].append(entry)

    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
