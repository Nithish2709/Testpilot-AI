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

### 1. Locust API Load Engine (Future Phase)
- Create `app/execution/engines/locust_engine.py` subclassing `ExecutionEngine`.
- Return `EngineType.LOCUST` for `engine_type`.
- `health_check()` verifies the `locust` package/worker runtime is available.
- `validate_configuration()` confirms all assigned tasks contain HTTP/API `WorkflowStepSpec` targets and valid concurrency counts.
- `execute()` translates `EngineTaskSpec.steps` into Locust user behaviors, executes load against `target_base_url`, and returns `EngineExecutionResult` populated with HTTP latencies (`MetricSample`), assertion checks (`StepOutcome`), and request/response traces (`EvidenceRef`).

### 2. Playwright Browser Engine (Future Phase)
- Create `app/execution/engines/playwright_engine.py` subclassing `ExecutionEngine`.
- Return `EngineType.PLAYWRIGHT` for `engine_type`.
- `health_check()` verifies `playwright` and Chromium browser binaries are installed.
- `validate_configuration()` validates UI selector/action steps and bounded browser concurrency.
- `execute()` runs headless browser journeys against `target_base_url` and returns `EngineExecutionResult` with UI assertions (`StepOutcome`), DOM/screenshot artifact references (`EvidenceRef`), and navigation timing samples (`MetricSample`).

### 3. Registration in ExecutionManager & Celery Integration
Register both engines in an `ExecutionManager([LocustExecutionEngine(), PlaywrightExecutionEngine()])` instance inside the worker runtime. Future Celery `execute_test_run_task()` will build an `ExecutionRequest` from `TestRun` + approved `WorkflowVersion`s, call `manager.execute(request)`, and persist `ExecutionResult` into `TestResult`, `PerformanceMetric`, `Evidence`, and `Defect` tables.
