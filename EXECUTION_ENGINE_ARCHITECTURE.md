# TestPilot AI — Phase 1.1: Execution Engine Foundation Architecture

## 1. Overview

`app/execution/` establishes the unified abstraction boundary between TestPilot AI's Test Orchestration layer (`Celery` / `TestRunService`) and concrete testing engines (**Locust** for API-level concurrent simulation and **Playwright** for real-browser functional workflows).

No engine-specific logic resides in the orchestration layer or AI agents.

```text
app/execution/
├── __init__.py       # Public exports
├── contracts.py      # Pydantic v2 Request, Task, Outcome, Metric, Evidence & Result models
├── exceptions.py     # ExecutionError hierarchy (UnknownEngine, Unavailable, InvalidConfig, Failed, Cancelled)
├── base.py           # Abstract ExecutionEngine interface
└── manager.py        # ExecutionManager registry, pre-flight validation & multi-engine coordinator
```

---

## 2. Core Contracts & Lifecycle States

### Standardized Execution States (`ExecutionStatus`)
`queued` -> `running` -> `completed` | `partial` | `failed` | `cancelled`

### Standardized Step Outcomes (`StepStatus`)
Aligned directly with `app.models.TestResult`: `passed`, `failed`, `skipped`, `error`.

### Key Pydantic Contracts (`app/execution/contracts.py`)
- **`ExecutionRequest`**: Validates `test_run_id`, `project_id`, SSRF-safe `target_base_url`, immutable `configuration_snapshot` bounds (`virtual_users` 1–500, positive `duration_seconds`, valid `ramp_up_seconds`), and allocated `EngineTaskSpec` list.
- **`EngineTaskSpec`**: Maps to `WorkflowExecution` / `SimulationTask` records (`workflow_id`, `version_id`, `persona_id`, `engine_type`, `virtual_users`, `steps`).
- **`EngineExecutionResult`**: Standardized output from an individual engine containing `step_outcomes` (`StepOutcome`), `metrics` (`MetricSample`), `evidence` (`EvidenceRef`), timestamps, and optional errors.
- **`ExecutionResult`**: Coordinated aggregate outcome across all invoked engines with check tallies (`total_checks`, `passed_checks`, `failed_checks`).

---

## 3. Integrating Future Engines (Locust & Playwright)

Future phases implement concrete adapters without altering `ExecutionManager`, API routes, or database models:

### 1. Locust API Load Engine (`app/execution/locust_engine.py` & `app/execution/locust_worker.py`)
- **`LocustExecutionEngine`** subclasses `ExecutionEngine` for `EngineType.LOCUST`.
- `health_check()` inspects package metadata (`locust`) and child worker entrypoint availability without importing `locust` or applying `gevent` monkey-patching in the parent FastAPI/Pytest process.
- `validate_configuration()` validates SSRF-safe `target_base_url`, HTTP methods, relative/same-origin step endpoints, duration/ramp-up/spawn-rate bounds, required parameters, and per-workflow virtual-user allocations (`1 <= task.virtual_users <= 500`, aggregate `<= 500`).
- **Process Isolation**: `execute()` spawns `app/execution/locust_worker.py` in a separate OS child process using JSON IPC (`--input`, `--output`, `--stop-flag`). The worker executes `gevent.monkey.patch_all()` before importing Locust or networking modules. Cancellation via `cancel(test_run_id)` writes the stop flag (and sends `SIGTERM` on POSIX) with a bounded `grace_period_seconds` before forced termination.

#### Workflow-Level Virtual User Allocation Policy (Phase 2.3)
- **Exact Per-Workflow Allocation (`fixed_count`)**: Each `EngineTaskSpec` translates to a dedicated dynamic `HttpUser` + `SequentialTaskSet` class with `fixed_count = task.virtual_users` (never weighted/probabilistic distribution). Steps execute deterministically in ascending `step_order` with configured think time (`min_think_time_ms`–`max_think_time_ms`).
- **Relationship with `configuration_snapshot`**:
  - **Exceeding configured total (`sum(task.virtual_users) > snapshot.virtual_users`)**: **Rejected** with `InvalidExecutionConfigError` / `ValidationError`. Allocations are never silently shrunk or redistributed.
  - **Matching configured total (`sum == snapshot.virtual_users`, or matching `locust_virtual_users`)**: Validated and spawned verbatim (`user_count = sum(task.virtual_users)`).
  - **Allocation below `snapshot.virtual_users`**:
    - By default (`strict_allocation=False`), `configuration_snapshot.virtual_users` acts as the **run-wide capacity ceiling** (preserving compatibility with hybrid multi-engine runs where other engines such as Playwright consume the remainder of `snapshot.virtual_users`), while Locust spawns **only the exact sum of its assigned workflow allocations** (`allocated_virtual_users`, never inflated to `snapshot.virtual_users`). `under_allocated: True` is surfaced in result metadata.
    - When `configuration_snapshot.strict_allocation=True` or `configuration_snapshot.locust_virtual_users` is explicitly set, under-allocation (`allocated != target`) is **rejected** before execution with `InvalidExecutionConfigError`.
- **Verification Telemetry**: The worker captures Locust's live `runner.user_classes_count` (on `events.spawning_complete` and polling snapshots) plus per-class `on_start` counts and exposes `workflow_allocations`, `requested_virtual_users`, `actual_spawned_virtual_users`, `spawning_completed`, and `allocation_verified` inside `EngineExecutionResult.metadata` (plus `actual_spawned_virtual_users` in `MetricSample`). Requested counts are never copied as actual counts.

### 2. Playwright Browser Engine (Future Phase)
- Create `app/execution/engines/playwright_engine.py` subclassing `ExecutionEngine`.
- Return `EngineType.PLAYWRIGHT` for `engine_type`.
- `health_check()` verifies `playwright` and Chromium browser binaries are installed.
- `validate_configuration()` validates UI selector/action steps and bounded browser concurrency.
- `execute()` runs headless browser journeys against `target_base_url` and returns `EngineExecutionResult` with UI assertions (`StepOutcome`), DOM/screenshot artifact references (`EvidenceRef`), and navigation timing samples (`MetricSample`).

### 3. Registration in ExecutionManager & Celery Integration
Register both engines in an `ExecutionManager([LocustExecutionEngine(), PlaywrightExecutionEngine()])` instance inside the worker runtime. Future Celery `execute_test_run_task()` will build an `ExecutionRequest` from `TestRun` + approved `WorkflowVersion`s, call `manager.execute(request)`, and persist `ExecutionResult` into `TestResult`, `PerformanceMetric`, `Evidence`, and `Defect` tables.
