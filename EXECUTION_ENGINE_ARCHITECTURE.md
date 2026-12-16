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

### 2. Playwright Browser Engine (`app/execution/playwright_engine.py` & `app/execution/playwright_worker.py` — Phase 3.4 Workflow Actions & Assertions)
- **`PlaywrightExecutionEngine`** subclasses `ExecutionEngine` for `EngineType.PLAYWRIGHT` and is registered via `register_playwright_engine(manager)`.
- **Lazy Package & Browser Binary Availability Checks**: `health_check()` inspects `importlib.util.find_spec("playwright")`, package metadata, `browsers.json` revisions, and OS browser installation directories without importing `playwright` or launching a browser. Distinguishes `PLAYWRIGHT_PACKAGE_MISSING`, `BROWSER_BINARY_MISSING`, `BROWSER_LAUNCH_FAILED`, and `CONTEXT_CREATION_FAILED`.
- **Supported Browser Actions & Assertions (Phases 3.3–3.4)**:
  - **Interaction Actions**: `navigate`, `click`, `fill`, `select`, `check`, `uncheck`, and `wait_for_element`.
  - **Assertion Actions (Phase 3.4)**:
    - `assert_visible`: uses Playwright `expect(locator).to_be_visible(timeout=...)` to verify the resolved element is attached and visible within the configured timeout; fails cleanly when hidden (`display: none`, `visibility: hidden`) or absent.
    - `assert_text`: requires non-empty `expected_value` and explicit `match_mode` (`TextMatchMode.EXACT` via `expect(locator).to_have_text(...)` or `TextMatchMode.PARTIAL` via `expect(locator).to_contain_text(...)`; defaults explicitly to `EXACT` when omitted by legacy callers). `BrowserStepSpec` rejects irrelevant cross-action fields (`expected_value`/`match_mode` on non-`assert_text`, `input_value` on non-`fill`/`select`, `url` on non-`navigate`, locators on `navigate`/`screenshot`) while preserving `extra="forbid"`.
  - All 7 `LocatorStrategy` values are supported: `css` (`page.locator`), `xpath` (`page.locator("xpath=...")`), `text` (`page.get_by_text`), `role` (`page.get_by_role`, supporting `role[name='...']` syntax), `label` (`page.get_by_label`), `placeholder` (`page.get_by_placeholder`), and `test_id` (`page.get_by_test_id`).
  - Phase 3.5+ actions (`screenshot`), DOM capture, and evidence storage remain intentionally unimplemented in Phase 3.4.
- **Step Ordering, Assertion Failure Behavior & Timeouts**:
  - Workflow steps execute deterministically in ascending `step_order`, applying per-step `timeout_ms` (falling back to `navigation_timeout_ms` for `navigate` and `action_timeout_ms` for element actions/assertions).
  - Records `StepOutcome` per step preserving `step_id`, `step_order`, `started_at`, `completed_at`, `latency_ms`, `expected_value`, and sanitized errors. Assertion errors never expose actual DOM HTML, passwords, tokens, or sensitive page text (`_BrowserAssertionError`), and never escalate into worker crashes.
  - Configurable `failure_policy`:
    - `stop_on_failure` (safe default — prevents cascading UI errors on broken page state by marking subsequent steps `skipped`).
    - `continue_on_failure` (records step/assertion failure and executes subsequent steps).
- **Process-Isolated Runtime & Cancellation**:
  - `execute()` spawns `app/execution/playwright_worker.py` in a dedicated OS child process inside an isolated per-run `TemporaryDirectory` using atomic JSON IPC (`--input`, `--output`, `--stop-flag`; no `pickle`, `eval`, or `exec`).
  - Launches **one** browser process (`chromium`, `firefox`, or `webkit`; `headless=True` by default) and creates `allocated_contexts` independent `BrowserContext` instances (`1..max_browser_contexts`) with one `Page` each (isolated cookies, `localStorage`, and `sessionStorage`).
  - Per-`test_run_id` cancellation checks `stop.flag` / `SIGTERM` before/between steps (marking unexecuted steps `skipped` and reporting `ExecutionStatus.CANCELLED`) with a bounded `grace_period_seconds` before forced termination, always closing pages, contexts, browser, and temp files in `finally`.
- **Navigation Security & Redirect Finding**:
  - Preserves SSRF validation (`validate_target_url(..., resolve_dns=True)`) and restricts `navigate` URLs to the authorized `target_base_url` origin before `page.goto()` and immediately post-navigation on `page.url` (defense-in-depth halting subsequent workflow steps if a redirect lands off-origin or on a restricted host).
  - **Architectural Redirect Finding:** Chromium's native C++ network stack follows server-side HTTP `301`/`302`/`307`/`308` `Location` headers internally without re-invoking Python `validate_target_url()` or `context.route()` handlers on each redirect hop. Therefore, preventing Chromium from even initiating a TCP socket connection to a private/loopback/link-local IP returned in an HTTP `3xx` redirect requires deploying a network-level egress SSRF proxy (`browser.launch(proxy=...)`) or network firewall isolation in a dedicated infrastructure phase.
  - Blocks script-injection payloads (`javascript:`, `vbscript:`, `<script`, `eval(`, `exec(`, etc.) and redacts all task `input_value` secrets and HTML tags from error messages.
- **Known Limitations & Binary Installation**:
  - Screenshot capture, DOM snapshots, and database/object-storage `Evidence` persistence belong to Phase 3.5+; `firefox` and `webkit` browser binaries require explicit installation (`python -m playwright install firefox webkit`).

### 3. Registration in ExecutionManager & Celery Integration
Register both engines in an `ExecutionManager([LocustExecutionEngine(), PlaywrightExecutionEngine()])` instance inside the worker runtime. Future Celery `execute_test_run_task()` will build an `ExecutionRequest` from `TestRun` + approved `WorkflowVersion`s, call `manager.execute(request)`, and persist `ExecutionResult` into `TestResult`, `PerformanceMetric`, `Evidence`, and `Defect` tables.
