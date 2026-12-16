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

### 2. Playwright Browser Engine (`app/execution/playwright_engine.py`, `app/execution/playwright_worker.py`, `app/execution/evidence_store.py` — Phase 3.5 Workflow, Assertions & Evidence Capture)
- **`PlaywrightExecutionEngine`** subclasses `ExecutionEngine` for `EngineType.PLAYWRIGHT` and is registered via `register_playwright_engine(manager)`.
- **Lazy Package & Browser Binary Availability Checks**: `health_check()` inspects `importlib.util.find_spec("playwright")`, package metadata, `browsers.json` revisions, and OS browser installation directories without importing `playwright` or launching a browser. Distinguishes `PLAYWRIGHT_PACKAGE_MISSING`, `BROWSER_BINARY_MISSING`, `BROWSER_LAUNCH_FAILED`, and `CONTEXT_CREATION_FAILED`.
- **Supported Browser Actions & Assertions (Phases 3.3–3.5)**:
  - **Interaction Actions**: `navigate`, `click`, `fill`, `select`, `check`, `uncheck`, and `wait_for_element`.
  - **Assertion Actions**:
    - `assert_visible`: uses Playwright `expect(locator).to_be_visible(timeout=...)` to verify the resolved element is attached and visible within timeout; fails cleanly when hidden or absent.
    - `assert_text`: requires non-empty `expected_value` and explicit `match_mode` (`TextMatchMode.EXACT` via `expect(locator).to_have_text(...)` or `TextMatchMode.PARTIAL` via `expect(locator).to_contain_text(...)`; defaults explicitly to `EXACT` when omitted by legacy callers). `BrowserStepSpec` rejects irrelevant cross-action fields while preserving `extra="forbid"`.
  - **Screenshot Capture (`screenshot`)**: captures viewport or `full_page` screenshots (`png` or `jpeg` with `quality`) at the exact workflow step via `page.screenshot(...)`, automatically masking `input[type='password']` plus configured `mask_selectors`. Writes in-memory bytes atomically only after validation and size checks pass.
  - **Sanitized DOM Snapshot Capture (`dom_snapshot`)**: captures a bounded accessibility-oriented tree via `page.locator(":root").aria_snapshot(...)` (using zero arbitrary JavaScript evaluation), enriched with sanitized `origin`, `url_path`, `page_title`, `empty` flag, and `redacted_fields_count` under schema `testpilot.dom_snapshot.v1`. Empty-body navigated pages succeed cleanly (`empty=True`); unnavigated (`about:blank`) or closed pages fail without emitting fake artifacts.
  - All 7 `LocatorStrategy` values are supported: `css`, `xpath`, `text`, `role`, `label`, `placeholder`, and `test_id`.
- **Controlled Local Artifact Storage & `EvidenceRef` Integration (`app/execution/evidence_store.py`)**:
  - Uses replaceable `EvidenceStore` ABC and `LocalEvidenceStore` implementation scoped under a configurable `evidence_root_dir` (default: OS temp `testpilot_ai_evidence/`, swappable later for S3/object storage).
  - Isolates each test run under `run-<test_run_id>/` with internally generated filenames (`{artifact_kind}_s{step_order:04d}_{id12}.{ext}`), rejecting arbitrary paths, traversal sequences (`..`), drive prefixes, NUL bytes, and empty `0`-byte files.
  - Uses atomic temp-file writes (`fsync` + `os.replace`) and enforces configurable size limits (`DEFAULT_MAX_SCREENSHOT_BYTES = 5 MiB`, `DEFAULT_MAX_DOM_SNAPSHOT_BYTES = 1 MiB`, plus per-run caps). Incomplete temp files are cleaned up on errors.
  - Worker JSON IPC transfers only metadata `EvidenceRef` pointers (`evidence_id`, `evidence_type`, `storage_path` relative to root, `content_type`, `step_id`, `step_name`, `file_size_bytes`, `captured_at`, `metadata`), never raw binaries or host absolute paths. Both worker (`save_artifact`) and parent (`verify_artifact`) verify file existence, readability, and byte count before attaching references to `StepOutcome.evidence` and `EngineExecutionResult.evidence`.
- **Privacy, Redaction, Step Ordering, Failure Policies & Security**:
  - Before writing `dom_snapshot` evidence, values from `input[type='password']`, configured `DomSnapshotConfig.sensitive_selectors`, task `input_value` secrets, custom `sensitive_patterns`, Bearer/Basic auth headers, JWT tokens, and sensitive key/label patterns are redacted to `[REDACTED]`. Cookies, storage, and headers are never captured or placed in evidence metadata.
  - Post-navigation validation checks `page.url` after `page.goto()` cleanly, and pre-navigation SSRF/origin validation blocks unauthorized URLs, `javascript:`/`vbscript:`/`data:` schemes, and code evaluation payloads. **Known Egress Redirect Limitation:** Chromium's C++ network stack follows server-side `3xx` `Location` redirects before Python hooks inspect hops; blocking malicious `3xx` redirects prior to TCP connection requires an egress SSRF proxy / firewall layer (out of scope for Phase 3.5).
  - `failure_policy` supports `stop_on_failure` (default, marking trailing steps `skipped`) and `continue_on_failure`; worker crashes (`PLAYWRIGHT_WORKER_CRASHED`) never emit false evidence references.
- **Database Persistence & Binary Installation Limitations**:
  - PostgreSQL `Evidence` DB persistence, S3 object storage, `Report` generation integration, and Firefox/WebKit binary downloads (`python -m playwright install firefox webkit`) are deferred to later phases.

### 3. Registration in ExecutionManager & Celery Integration
Register both engines in an `ExecutionManager([LocustExecutionEngine(), PlaywrightExecutionEngine()])` instance inside the worker runtime. Future Celery `execute_test_run_task()` will build an `ExecutionRequest` from `TestRun` + approved `WorkflowVersion`s, call `manager.execute(request)`, and persist `ExecutionResult` into `TestResult`, `PerformanceMetric`, `Evidence`, and `Defect` tables.
