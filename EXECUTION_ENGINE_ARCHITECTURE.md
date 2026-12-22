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
- **Known Architectural & Scope Limitations**:
  - **PostgreSQL `Evidence` Persistence Implemented (Phase 3.6):** See Section 4 below for `EvidenceStore` <-> PostgreSQL integration. S3 object storage, `Report` generation integration, API evidence endpoints, and Firefox/WebKit binary downloads (`python -m playwright install firefox webkit`) remain deferred to later phases.

### 3. Registration in ExecutionManager & Celery Integration
Register both engines in an `ExecutionManager([LocustExecutionEngine(), PlaywrightExecutionEngine()])` instance inside the worker runtime. Future Celery `execute_test_run_task()` will build an `ExecutionRequest` from `TestRun` + approved `WorkflowVersion`s, call `manager.execute(request)`, and persist `ExecutionResult` into `TestResult`, `PerformanceMetric`, `Evidence`, and `Defect` tables.

---

## 4. Browser Evidence Persistence Architecture (Phase 3.6)

### End-to-End Persistence Flow
1. **Capture & Local Store**: `playwright_worker.py` captures viewport/full-page screenshots or sanitized DOM snapshots and atomically stores bytes in `EvidenceStore` (`LocalEvidenceStore`).
2. **IPC Metadata Pointer**: Worker emits lightweight `EvidenceRef` JSON metadata (zero DB access inside `playwright_worker.py` and zero raw binaries over IPC).
3. **Parent Verification**: `PlaywrightExecutionEngine` verifies every `EvidenceRef` artifact in `LocalEvidenceStore` before returning `EngineExecutionResult`.
4. **Service Verification & DB Persistence**: `EvidenceService` (`app/services/evidence_service.py`) validates run status, `result_id` ownership, relative path boundaries, and re-verifies artifact presence/size in `EvidenceStore`, then delegates to `EvidenceRepository` (`app/repositories/domain.py`) inside a single atomic transaction against the existing `evidence` table (`app/models/Evidence.py`).
5. **Authorized Retrieval**: `EvidenceService` retrieves `EvidenceOut` DTOs or streams verified artifact bytes via `EvidenceStore.read_artifact(...)` only after enforcing project ownership/RBAC via `TestRunService.get_run_or_403(...)`.

### `EvidenceStore` vs PostgreSQL Responsibilities
- **`EvidenceStore` (`app/execution/evidence_store.py`)**: Owns binary/JSON artifact storage (`run-<test_run_id>/<generated_filename>`), atomic writes, byte-size bounds, path containment, existence/readability verification, listing per-run files, and safe single-file deletion during orphan cleanup.
- **PostgreSQL (`evidence` table via `EvidenceRepository`)**: Stores queryable metadata (`evidence_id`, `test_run_id`, `result_id`, `defect_id`, `evidence_type`, relative `storage_path`, `content_type`, `step_id`, `file_size_bytes`, `captured_at`, sanitized `evidence_metadata`, `created_at`) and enforces uniqueness via PK `evidence_id` and `uq_evidence_run_storage_path`. No raw binary blobs or absolute host filesystem paths are stored in PostgreSQL or returned in `EvidenceOut`.

### Database Relationships & Migration `0004_evidence_metadata`
- Reuses `app.models.Evidence`, `TestRun`, `TestResult`, and `Defect` without creating duplicate tables or inventing unsupported FKs.
- **Migration `alembic/versions/0004_evidence_metadata.py`** adds four nullable metadata columns (`step_id`, `file_size_bytes`, `captured_at`, `evidence_metadata`), `ck_evidence_file_size_non_neg`, `uq_evidence_run_storage_path`, and `idx_evidence_result_id`.
- **Schema Relationship Gap (`workflow_id` / `task_id`)**: `evidence` links directly to `test_runs` (`test_run_id`), `test_results` (`result_id`), and `defects` (`defect_id`), but has no direct foreign key to `workflows` or `simulation_tasks`. When `result_id` is linked, workflow/task lineage resolves via `TestResult.task_id -> SimulationTask.workflow_id` and `TestResult.execution_id -> WorkflowExecution.version_id`; for standalone captures without a persisted `TestResult`, sanitized `task_id`/`workflow_id` identifiers are recorded inside `evidence_metadata`. If strict relational querying by task/workflow without `TestResult` becomes necessary later, the smallest schema extension would be adding nullable `task_id UUID REFERENCES simulation_tasks(task_id) ON DELETE SET NULL` to `evidence`.

### Transaction Behavior & Orphan Cleanup Strategy
- All artifacts in a batch are verified *before* staging DB inserts; missing/mismatched artifacts fail fast without committing partial rows.
- `SQLAlchemyError` / `OperationalError` / `IntegrityError` triggers `db.rollback()` and raises an explicit domain exception (`ServiceUnavailableError`, `ConflictError`, or `AppError`)—failures are never silently reported as persisted.
- Failed DB commits, worker crashes mid-write, or run cancellations after file creation can leave unreferenced files on disk (**orphaned artifacts**). `EvidenceService.find_orphaned_artifacts(...)` reconciles `EvidenceStore.list_run_artifacts(...)` against PostgreSQL `evidence` rows (and flags broken DB links if files vanish), while `EvidenceService.cleanup_orphaned_artifacts(..., dry_run=False)` deletes only unpersisted files within `run-<test_run_id>/`. Callers may also opt into `cleanup_orphans_on_rollback=True` during persistence.

### Evidence Retrieval Security & Privacy
- Read and cleanup operations enforce `TestRunService.get_run_or_403` (project owner or `admin`), and write/cleanup operations enforce `ensure_writer` (blocking `viewer` accounts).
- Relative identifier validation (`validate_relative_storage_path`) rejects blank strings, leading `/`, `\`, Windows drive prefixes, `.`/`..` traversal segments, NUL bytes, and cross-run prefixes (`storage_path` must remain under `run-<test_run_id>/`).
- `sanitize_evidence_metadata` drops path-exposure keys (`root_dir`, `abs_path`, `local_path`, etc.) and redacts credentials, cookies, Bearer/Basic tokens, JWT tokens, headers, and browser storage state before DB persistence and prior to returning `EvidenceOut`.

### PostgreSQL Migration & Persistence Verification (Phase 3.7)
- **Verified Target Database**: Local PostgreSQL **18.0** (`180000`, `PostgreSQL 18.0 on x86_64-windows`) using isolated dedicated test databases (`testpilot_ai_test` and ephemeral per-run migration DBs — never the primary `testpilot_ai` database).
- **Verified Alembic Revision**: `alembic upgrade head` executed cleanly from base through `0001_initial_schema -> 0002_reconciled_schema -> 0003_stage7_updates -> 0004_evidence_metadata (head)`, and reversible `downgrade 0003_stage7_updates` + re-upgrade to `0004_evidence_metadata` succeeded while preserving pre-existing `evidence` rows.
- **Verified PostgreSQL Schema (`public.evidence`)**:
  - Added columns verified via `information_schema.columns`: `step_id` (`varchar(100)`, nullable), `file_size_bytes` (`int4`, nullable), `captured_at` (`timestamptz`, nullable), and `evidence_metadata` (`jsonb`, nullable; aligned with `Evidence.evidence_metadata` via `.with_variant(postgresql.JSONB(), "postgresql")`).
  - Constraints & indexes verified via `pg_constraint` / `pg_indexes`: `ck_evidence_file_size_non_neg`, `ck_evidence_type`, `uq_evidence_run_storage_path` (`UNIQUE (test_run_id, storage_path)`), `evidence_pkey`, `idx_evidence_test_run_id`, and `idx_evidence_result_id`.
- **Verified PostgreSQL Integration Behavior (`tests/test_postgresql_evidence_migration.py`)**: Screenshot/DOM snapshot persistence, run & result retrieval, idempotent vs strict duplicate handling, SQL-level `uq_evidence_run_storage_path` and `ck_evidence_file_size_non_neg` enforcement, atomic missing-artifact batch rejection, PostgreSQL transaction rollback, and owner/viewer RBAC rejection.
- **Remaining Database & Platform Limitations**:
  - Direct FK columns for `workflows`/`simulation_tasks` on `evidence` remain absent (workflow/task correlation uses `TestResult` or sanitized `evidence_metadata`).
  - Earlier pre-Phase-3.6 tables (`workflow_executions`, `workflow_versions`, `simulation_tasks`, `test_runs`) still show minor `alembic check` type/index metadata differences between ORM models and migrations `0001`–`0003` (outside `evidence`).
  - S3/object storage, report-generation integration, and Celery task persistence hooks remain deferred to later phases.

---

## 5. Secure Evidence Retrieval API (Phase 3.8)

### Implemented Endpoints (`app/api/v1/evidence.py`)
- **`GET /api/v1/test-runs/{test_run_id}/evidence`**: Lists paginated (`page`, `page_size`, `sort_by`, `sort_order`) and optionally type-filtered `EvidenceOut` records via `EvidenceService.list_by_run()` wrapped in the standard `ApiResponse[PaginatedData[EvidenceOut]]` envelope.
- **`GET /api/v1/evidence/{evidence_id}`**: Retrieves a single `EvidenceOut` DTO via `EvidenceService.get_evidence_or_403()` wrapped in `ApiResponse[EvidenceOut]`.
- **`GET /api/v1/evidence/{evidence_id}/content`**: Streams verified screenshot bytes or sanitized DOM snapshot JSON directly via `StreamingResponse` (not wrapped in JSON) using FastAPI's `get_evidence_store()` dependency (`app/api/deps.py`, backed by `Settings.evidence_root_dir` / `LocalEvidenceStore`).

### Authorization, Artifact Retrieval & Error Handling
- Reuses existing JWT authentication (`get_current_user`) and project/run ownership rules (`TestRunService.get_run_or_403`):
  - **Unauthenticated**: `401` (`MISSING_TOKEN` / `INVALID_TOKEN`).
  - **Admin & Project Owner/Developer**: full read access.
  - **Viewer**: read-only access permitted when owning the project (`get_run_or_403` allows read, while `ensure_writer` restricts writes); unrelated viewers are denied.
  - **Cross-Project Access**: `/test-runs/{test_run_id}/evidence` returns `403` (`FORBIDDEN_PROJECT_ACCESS`, matching `/test-runs/{id}/results`), whereas `/evidence/{evidence_id}` and `/evidence/{evidence_id}/content` catch `AuthorizationError` and return the identical `404` `EVIDENCE_NOT_FOUND` envelope returned for missing records so attackers cannot probe `evidence_id` existence.
- **Artifact & Header Safety**:
  - Client requests never supply filesystem paths; `EvidenceService.retrieve_artifact_bytes()` validates stored paths against `run-<test_run_id>/` and `LocalEvidenceStore.resolve_safe_path()` (`422 INVALID_EVIDENCE_PATH` on tampered/traversal paths, `404 EVIDENCE_ARTIFACT_MISSING` when absent, `503 EVIDENCE_STORAGE_ERROR` on storage read errors—without leaking host paths or stack traces).
  - Content types are validated against a strict safe allowlist (`image/png`, `image/jpeg`, `application/json`, `text/plain`, `application/octet-stream`), DOM snapshots pass through defense-in-depth key/token sanitization (`_sanitize_dom_snapshot_bytes`), and responses carry server-generated `Content-Disposition: attachment; filename="..."`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store`.
- **Phase 3.8 Test Verification (`tests/test_evidence_api.py`)**: Verified listing, metadata retrieval, binary PNG download, sanitized DOM download, pagination/filtering, 401/403/404 ownership & non-leaking existence semantics, viewer policy, missing artifact `404`, path traversal/tampered path `422`, safe MIME fallback, and server-generated `Content-Disposition`.
- **Remaining API Limitations**:
  - `GET /api/v1/evidence/{evidence_id}/content` buffers the artifact payload from `LocalEvidenceStore.read_artifact()` before streaming (`StreamingResponse`); chunked streaming or pre-signed S3 URLs will be added with remote object storage integration.
  - Report-generation integration and Celery task ingestion hooks remain out of scope.

---

## 6. Evidence Lifecycle Management (Phase 3.9)

### Deletion Consistency Strategy (`EvidenceService.delete_evidence`)
Because local filesystem unlinks and PostgreSQL transactions cannot share a single ACID commit, `delete_evidence()` enforces **DB-first two-phase deletion**:
1. Enforces `ensure_writer` (blocking `viewer` accounts) and run ownership via `TestRunService.get_run_or_403`.
2. Blocks deletion if the parent `TestRun` is still active (`status in {"queued", "running"}` -> `ConflictError("TEST_RUN_ACTIVE")`).
3. Validates `storage_path` strictly inside the run's root-contained folder (`run-<test_run_id>/`).
4. **Phase 1 (PostgreSQL Commit First)**: Deletes the `evidence` row and commits (`db.commit()`). If PostgreSQL fails or is unavailable, `db.rollback()` runs and the artifact file on disk is **never deleted**.
5. **Phase 2 (Storage Delete After Commit)**: Calls `EvidenceStore.delete_artifact()`. If the file was already absent, deletion finishes cleanly with no dangling DB row; if `OSError` / `EvidenceStorageError` prevents immediate unlinking, `EvidenceDeletionResult` sets `orphan_pending_cleanup=True` so subsequent reconciliation sweeps reclaim the unreferenced file cleanly.
6. Emits an `EVIDENCE_DELETE` structured audit event without exposing filesystem paths.

### Retention Configuration (`app/core/config.py`)
- `evidence_retention_days` (`EVIDENCE_RETENTION_DAYS`, default `30`, range `0..3650`; `0` disables age-based expiry).
- `evidence_cleanup_enabled` (`EVIDENCE_CLEANUP_ENABLED`, default `True`; setting `False` disables automatic retention & orphan cleanup).
- `evidence_cleanup_batch_size` (`EVIDENCE_CLEANUP_BATCH_SIZE`, default `100`, bounded `1..1000` per cleanup pass).
- Cutoff timestamps (`EvidenceService.calculate_retention_cutoff`) always evaluate in **UTC** against `coalesce(Evidence.captured_at, Evidence.created_at)`.

### Cleanup & Reconciliation Flow (`EvidenceService.run_lifecycle_cleanup`)
- **Active Run Protection**: Excludes `TestRun.status in ('queued', 'running')` from both expired DB deletion and orphan storage cleanup (`active_runs_protected_count`).
- **Bounded Batch & Error Isolation**: Processes up to `batch_size` expired records and up to `batch_size` orphan artifacts per run; single-item DB or filesystem failures are recorded in `failed_operations` (using safe IDs/relative identifiers only) without halting the remaining batch.
- **Reconciliation & Broken-Link Detection**: Scans immediate `run-<uuid>` subdirectories inside `LocalEvidenceStore` for unreferenced orphan files and inspects DB records via `verify_artifact()` to report `missing_artifact_evidence_ids`. Supports `dry_run=True` and emits `EVIDENCE_LIFECYCLE_CLEANUP` audit logs.

### API Deletion & Background Task Behavior
- **`DELETE /api/v1/evidence/{evidence_id}`** (`app/api/v1/evidence.py`): Requires authentication and writer permissions (`viewer` gets `403 INSUFFICIENT_PERMISSIONS`), translates unrelated-project `FORBIDDEN_PROJECT_ACCESS` into `404 EVIDENCE_NOT_FOUND` (no existence leakage), supports `Idempotency-Key` replays, and returns `ApiResponse[EvidenceDeleteOut]`.
- **Celery Cleanup Task (`testpilot.cleanup_evidence` in `app/workers/tasks.py`)**: Executes `run_lifecycle_cleanup()` asynchronously outside HTTP handlers, enforces single-flight concurrency via `CacheBackend.acquire_lock("lock:evidence_cleanup")` / `release_lock`, supports `dry_run`, logs structured task summaries, and configures bounded retries (`max_retries=2`, `default_retry_delay=30`) on transient DB/IO failures.
- **Scheduling Gap & Remaining Limitations**: Periodic scheduling (e.g., Celery Beat crontab entry) is intentionally left to deployment configuration rather than introducing a separate in-process scheduler daemon. Frontend evidence UI, S3 object storage, and report-generation integration remain out of scope.

---

## 7. Unified Execution Result Processing (Phase 4.1)

### Architecture & Result Normalization (`app/services/result_processing_service.py`)
`ResultProcessingService` converts heterogeneous engine outputs (`ExecutionResult` and `EngineExecutionResult` from Locust and Playwright) into normalized intermediate structures (`NormalizedStepResult`, `NormalizedMetricRecord`, `NormalizedExecutionBundle`) and persists them into the existing PostgreSQL schema (`TestResult`, `PerformanceMetric`, and `Evidence`):
- **Engine-to-Database Mapping**:
  - `StepOutcome` -> `TestResult`: maps `status` (`passed`, `failed`, `skipped`, `error`), `test_name`, sanitized `error_message` & `expected_value`, optional valid `task_id` (`SimulationTask` FK) and `execution_id` (`WorkflowExecution` FK), plus structured JSON in `actual_value` preserving `engine_type`, `execution_status`, `workflow_id`, `task_id`, `step_id`, `step_order`, `started_at`, `completed_at`, `duration_ms`, `http_status_code`, `error_category`, `evidence_ids`, and sanitized engine context.
  - Engine-level `FAILED` outcomes (when worker crashed or errored without step coverage) -> synthesized `TestResult` with `status="error"` and deterministic `error_category` (`worker_crash`, `timeout`, `execution_error`, `assertion_failure`, etc.).
  - `MetricSample` -> `PerformanceMetric`: persists measured metrics (`total_requests`, `failed_requests`, `throughput`, `error_rate`, `avg_response_time`, `median_response_time`, `p95_response_time`, `p99_response_time`, `min_response_time`, `max_response_time`, Playwright step counts) alongside measurement intervals (`interval_started_at`, `interval_ended_at`, `measurement_interval_seconds`), `canonical_metric`, and sanitized engine metadata in `labels`. Unavailable metrics are never fabricated.
- **Evidence Association Flow**: After `TestResult` records are flushed inside the transaction, `ResultProcessingService` delegates to `EvidenceService.persist_engine_result(..., auto_commit=False)`, linking Playwright screenshot and DOM snapshot `Evidence` rows to their exact `TestResult.result_id` while enforcing duplicate prevention, relative path validation, and missing-artifact checks.
- **Transaction, Reference & Idempotency Guarantees**:
  - Validates `TestRun` existence, RBAC/ownership, cancellation rules, `Workflow` project membership, and `SimulationTask` / `WorkflowExecution` run membership prior to persistence.
  - Executes `TestResult`, `PerformanceMetric`, `Evidence`, and terminal `TestRun` status transitions under **one atomic DB commit**—any missing evidence artifact or DB failure rolls back everything safely.
  - Uses deterministic UUIDv5 keys for `result_id` and `metric_id` alongside existing `Evidence` uniqueness controls so duplicate processing is idempotent (`on_duplicate="ignore"`) or explicitly rejected (`on_duplicate="raise"`).
- **Phase 4.1 Test Verification & Remaining Limitations**:
  - Verified in `tests/test_result_processing.py` across Playwright success/failure/timeout/skipped steps, Locust metrics without fabrication, hybrid partial failures, evidence-to-result linking, idempotent & strict duplicate handling, atomic rollback, missing test run, invalid task/workflow/execution associations, cancelled executions, and secret redaction.
  - **Remaining Limitations**: `locust_worker.py` currently emits average/min/max response times, throughput, error rate, and counts (percentiles such as median/p95/p99 are normalized when present in engine output rather than fabricated); `execute_test_run_task` Celery orchestration, AI result analysis, Defect persistence, and Report generation remain deferred to subsequent phases.

---

## 8. Execution Orchestration Integration (Phase 4.2)

### Orchestration Flow (`app/services/execution_orchestration_service.py`)
`ExecutionOrchestrationService` provides a FastAPI- and Celery-independent orchestration boundary connecting `ExecutionManager` with `ResultProcessingService`:
`TestRun Validation -> Snapshot Request Build -> Preflight Engine Validation -> Run Transition (queued -> running) -> ExecutionManager.execute() -> Stale/Cancellation Check -> ResultProcessingService.process_execution_result() -> OrchestrationOutcome`.

### Lifecycle, Locking & Snapshot Guarantees
- **State Machine**: Only `queued` runs may enter orchestration (`running` raises `ConflictError("TEST_RUN_ALREADY_RUNNING")`; terminal `completed`/`failed`/`cancelled` runs raise `ConflictError("INVALID_RUN_STATE")`).
- **Duplicate Dispatch Prevention**: Acquires a short-lived exclusive lock (`CacheBackend.acquire_lock("lock:test_run_exec:<test_run_id>")`) before persisting `queued -> running`, releasing it in `finally`.
- **Immutable Snapshots**: Deep-copies `TestRun.configuration_snapshot` and `SimulationTask.workflow_snapshot` when constructing `ExecutionRequest`; validates cross-project `Workflow`, cross-run `SimulationTask`, and cross-run `WorkflowExecution` associations prior to launching any engine.
- **No Premature Completion**: `TestRun.status` stays `running` until `ResultProcessingService` atomically commits `TestResult`, `PerformanceMetric`, `Evidence`, and terminal status. Result-processing or DB failures roll back cleanly and transition active runs to `failed` while re-raising explicit errors.

### Cancellation, Timeout & Observability
- **`cancel_test_run()`**: Marks `TestRun.status = "cancelled"` in PostgreSQL *before* calling `ExecutionManager.cancel()`, ensuring concurrent workers returning late non-cancelled results hit the stale-result guard (`TEST_RUN_CANCELLED`) and cannot overwrite a cancelled run.
- **Timeout Handling & Worker Cleanup Hardening (Phase 4.2.1)**: Optional `execution_timeout_seconds` runs `ExecutionManager.execute()` on a managed single-worker executor without blocking in `shutdown(wait=True)`. On timeout, it calls `ExecutionManager.cancel()`, waits up to `timeout_cleanup_grace_seconds` (default `5.0s`) for the thread to exit, and distinguishes outcomes:
  - **Clean exit (`EXECUTION_TIMEOUT`)**: worker exited within grace period; `TestRun.status` transitions to `failed` and the dispatch lock is released.
  - **Lingering thread (`EXECUTION_TIMEOUT_CLEANUP_PENDING`)**: Python threads cannot be force-killed safely; `TestRun.status` remains `running` (never falsely marked `failed` while silently active), the dispatch lock remains held, and the future is tracked in `active_timed_out_run_ids()` until its `done_callback` releases the lock on exit.
- **Structured Telemetry**: Propagates `test_run_id`, `execution_id`, `correlation_id` (via `correlation_id_ctx`), `engines`, `duration_ms`, `final_status`, `run_status`, and `error_category` through `structlog` and audit logs with `sanitize_text_secrets()`.
- **Remaining Limitations**: AI defect/root-cause analysis, report generation, and distributed multi-node execution remain deferred to subsequent phases.

---

## 9. Celery Execution Lifecycle Integration (Phase 4.3)

### Dispatch Flow & JobStore Integration (`app/workers/dispatcher.py`, `app/core/cache.py`)
- `TestRunService.start_run()` creates the `TestRun` and calls `enqueue_async_job(..., prevent_duplicate_active=True, raise_on_dispatch_error=True)`.
- `enqueue_async_job()` registers the job in `JobStore`, tracks active resource dispatch (`active_job:test_run:<test_run_id>`), propagates `correlation_id` in both task kwargs and Celery headers, and submits only JSON-serializable identifiers/parameters (never ORM instances or sessions).
- If `apply_async()` fails (broker unavailable / submission error), the job is immediately marked `failed` (`error_category="broker_unavailable"`) rather than left permanently `queued`, `TestRun` is transitioned to `failed`, and `ServiceUnavailableError("BROKER_UNAVAILABLE")` is raised.

### Worker Responsibilities & Session Lifecycle (`app/workers/tasks.py`)
- `execute_test_run_task` (`testpilot.execute_test_run`, `max_retries=2`, `default_retry_delay=10`) opens its own fresh SQLAlchemy session per invocation and always closes it in `finally`.
- Worker module import never eagerly imports or launches Locust/gevent or Playwright; `_build_default_orchestration_service()` registers both engine adapters lazily at execution time.
- Job statuses explicitly map `ExecutionStatus` values (`queued`, `running`, `completed`, `partial`, `failed`, `cancelled`), carrying `job_id`, `test_run_id`, `execution_id`, `correlation_id`, `run_status`, `duration_ms`, `error_category`, and sanitized `error_message` (`sanitize_text_secrets()`).

### Retry & Cancellation Policy
- **Retryable (ONLY pre-execution transient infrastructure errors)**: `OperationalError` / `InterfaceError` occurring *before* `TestRun` starts triggers bounded `self.retry()` (marking `JobStore` back to `queued` with `retry_attempt`); retry exhaustion marks the job `failed` (`retries_exhausted=True`).
- **Terminal (NO automatic retry)**: Once execution may have started, engine failures, timeouts, validation/state conflicts, and unexpected worker exceptions record terminal `failed` status instead of blind-retrying and duplicating execution. Duplicate deliveries against `running`/`completed`/`failed` runs exit cleanly without re-executing.
- **Cancellation**: `TestRunService.cancel_run()` is idempotent on already-cancelled runs, persists `TestRun.status = "cancelled"`, synchronizes the active `JobStore` record to `cancelled`, and delegates to `ExecutionOrchestrationService.cancel_test_run()` when provided. Queued tasks check `run.status == "cancelled"` before starting engines.
- **Known Limitations**: Horizontal multi-node Celery execution is not verified in this workspace (in-memory `CacheBackend` fallback is single-process; production deployments require Redis). AI defect analysis, report generation, and frontend UI remain deferred.

---

## 10. Execution Lifecycle Recovery and Reconciliation (Phase 4.4)

### Reconciliation Architecture (`app/services/execution_reconciliation_service.py`)
`ExecutionReconciliationService` detects and classifies inconsistencies across `TestRun` (PostgreSQL), `JobStore` (Redis/in-memory), ownership-aware execution locks (`lock:test_run_exec:<test_run_id>`), optional Celery task state lookup, and active in-process lingering timeout futures without introducing any new database tables or job systems.

### Decision Rules & Worker Crash Recovery
- **`stale_execution_lock` (safe repair)**: Releases leftover lock using the exact observed ownership token (`CacheBackend.release_lock`) when `TestRun` is terminal and no lingering future is active.
- **`run_cancelled_job_active` (safe repair)**: Preserves `cancelled` `TestRun`, syncs `JobStore` to `cancelled`, clears active job pointer.
- **`results_persisted_job_stale` (safe repair)**: Preserves terminal (`completed`/`failed`) `TestRun` and persisted `TestResult` records; syncs `JobStore` to match and clears active job pointer.
- **`job_failed_run_running` (safe repair)**: Marks `TestRun` as `failed` and clears active job pointer when no active lock or lingering worker exists.
- **`celery_task_failed` (conditional)**: If no active lock/lingering worker holds the run, marks `TestRun` and `JobStore` as `failed` (`error_category="celery_worker_failure"`) with secret-redacted diagnostics. Otherwise marked `manual_investigation` (`active_lock_protected`).
- **`job_queued_never_submitted` (safe repair)**: Marks both `JobStore` and `TestRun` as `failed` (`error_category="dispatch_missing"`) only when submission is confirmed missing and age exceeds `queued_submission_grace_seconds` (default `120s`).
- **`abandoned_running_run` (safe repair)**: Marks `TestRun` and `JobStore` as `failed` (`error_category="worker_crash_abandoned"`) when no lock or lingering future exists and elapsed time exceeds `abandoned_run_grace_seconds` (default `600s`). Preserves any already-persisted `TestResult` rows and never blindly restarts an uncertain execution.
- **`job_running_run_queued` (manual investigation)**: Flagged without automatic mutation because a worker may be mid-transition.

### Ownership-Aware Locking (`app/core/cache.py`)
- `acquire_lock()` generates globally unique tokens (`<timestamp>:<uuid4.hex>`).
- `release_lock()` and `renew_lock()` execute atomic Redis Lua compare-and-delete / compare-and-expire scripts (returning `bool`) so a stale worker can never release or extend a newer worker's lock.
- `get_lock_owner()` and `get_lock_ttl()` expose read-only lock diagnostics; `JobStore.clear_active_job()` uses atomic ownership-aware release when `job_id` is supplied.

### Cancellation API Wiring (`app/api/deps.py`, `app/api/v1/test_runs_reports.py`)
- `POST /api/v1/test-runs/{test_run_id}/cancel` now injects a lazy singleton `ExecutionOrchestrationService` via `Depends(get_execution_orchestration_service)` into `TestRunService.cancel_run(...)`, ensuring running cancellations reach `ExecutionOrchestrationService.cancel_test_run()` and target engine workers without eagerly importing Locust or Playwright during FastAPI startup.

### Maintenance Interface & Known Limitations
- Supports `reconcile_test_run(...)` and bounded `reconcile_batch(..., limit=50, dry_run=False)` with per-record exception isolation and structured `ReconciliationSummary` counts (`inspected`, `repaired`, `skipped`, `failed`, `manual_investigation`).
- **Known Limitations**: Celery Beat scheduling is intentionally not configured in Phase 4.4. Cross-node crash recovery guarantees depend on shared Redis backing and live Celery result-backend inspection; the in-memory fallback only covers single-process execution.

---

## 11. Distributed Execution Coordination & Integration Verification (Phase 4.5)

### Shared-State Boundaries
- **PostgreSQL (Authoritative Source of Truth)**: `TestRun.status`, `TestResult`, `PerformanceMetric`, `Evidence` metadata, and atomic conditional transitions.
- **Redis (`CacheBackend` / `JobStore`)**: Cross-process execution locks (`lock:test_run_exec:<test_run_id>`), active-job claims (`active_job:test_run:<test_run_id>`), and `JobStore` status records. Falls back to process-local memory only when `require_distributed=False`.
- **Process-Local State**: `ExecutionOrchestrationService._lingering_futures` and engine subprocess registries (`LocustExecutionEngine`, `PlaywrightExecutionEngine`) track handles local to the worker process that spawned them.

### Hardened Coordination Guarantees
- **Atomic Redis Reconnection & Fail-Closed Option (`app/core/cache.py`)**: `CacheBackend` now retries Redis after a bounded cooldown (`reconnect_interval_seconds=5.0`) instead of latching disconnected permanently. `acquire_lock(..., require_distributed=True)` fails closed (`RuntimeError`) when Redis is unreachable instead of silently falling back to process-local memory.
- **Atomic Duplicate-Dispatch Claim (`app/workers/dispatcher.py`)**: `enqueue_async_job(..., prevent_duplicate_active=True)` uses `JobStore.claim_active_job()` (`SET NX EX` on Redis; lock-guarded check-and-set in memory) to prevent concurrent check-then-set dispatch races.
- **Cross-Process DB Exclusivity (`app/services/execution_orchestration_service.py`, `app/services/execution_reconciliation_service.py`)**:
  - `queued -> running` uses an atomic conditional `UPDATE test_runs SET status='running' WHERE test_run_id=:id AND status='queued'`. Even if a Redis lock expires while a worker is still active, a second process cannot start duplicate execution.
  - `_mark_run_failed_if_active()` and `ExecutionReconciliationService._mark_run_failed()` use atomic conditional `UPDATE ... WHERE status IN ('queued', 'running')`, and `orchestrate_test_run()` calls `db.expire_all()` before checking cancellation so stale workers cannot overwrite a `cancelled` or `completed` run.

### Verification Status & Honest Limitations
- **Verified in Unit / Concurrency Tests** (`tests/test_distributed_coordination.py`): fail-closed Redis locking, reconnect cooldown, concurrent `claim_active_job()` duplicate-dispatch race (6 threads, exactly 1 wins), and reconciliation preservation of `cancelled`/`completed` runs.
- **Verified in Real Multi-Process PostgreSQL Tests** (`tests/test_distributed_coordination.py`): two spawned OS processes racing `queued -> running` (exactly 1 wins) and API cancellation racing stale worker failure finalization (`cancelled` always preserved).
- **Not Verified in This Environment**: Live Redis (`localhost:6379`) is not running in this workspace, so real Redis Lua locking tests (`test_real_redis_lock_ownership_and_atomic_claim`) and real multi-process Celery broker/worker tests are explicitly skipped / unverified here. They must be run in an environment with a live Redis server and dedicated Celery broker/worker before claiming full multi-node broker verification.

---

## 12. Real Redis & Celery Multi-Worker Integration Verification (Phase 4.6)

### Reusable Integration Infrastructure (`tests/integration_fixtures.py`, `tests/test_real_redis_celery_integration.py`)
- **Isolation**: Real Redis tests use `TEST_REDIS_URL` (defaults to DB `15` on the configured Redis host) with per-test unique prefixes deleted via `SCAN`+`DELETE` (never `FLUSHALL`). Real Celery tests use `TEST_CELERY_BROKER_URL` (defaults to DB `14`) and unique per-test queues (`testpilot.it.<hex>`).
- **No Silent Mock Fallback**: Tests call `require_live_redis()` and explicitly call `pytest.skip(...)` when Redis is unreachable; skipped tests are never reported as verified guarantees.
- **Worker Lifecycle**: `start_celery_worker_subprocess()` launches isolated `celery -A app.workers.celery_app:celery_app worker --pool=solo -Q <queue>` processes and `stop_celery_worker_subprocess()` terminates them cleanly with bounded kill fallback.

### Test Execution Instructions (When Redis Is Running)
1. Start an isolated local Redis server (for example via Docker Desktop: `docker run --rm -p 6379:6379 redis:7-alpine`).
2. Optionally set `TEST_REDIS_URL` (e.g. `redis://127.0.0.1:6379/15`) and `TEST_CELERY_BROKER_URL` (e.g. `redis://127.0.0.1:6379/14`).
3. Run: `pytest -v tests/test_real_redis_celery_integration.py tests/test_distributed_coordination.py`.

### Verified vs. Unverified Status in This Workspace
- **Verified**: Unit & mocked concurrency tests, real multi-process PostgreSQL 18.0 atomic `queued -> running` exclusivity, and cross-process PostgreSQL cancellation-vs-stale-fail tests.
- **Not Verified (Explicitly Skipped)**: Neither a local Redis server (`127.0.0.1:6379`) nor the Docker Desktop Linux engine (`dockerDesktopLinuxEngine`) was running in this environment. Real Redis Lua lock exclusivity, real Redis `claim_active_job()` races, and real two-worker Celery broker delivery remain **unverified** until executed against a live Redis server.

### Deployment Requirements
- Production and staging deployments must configure shared Redis (`REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`) and disable `CELERY_TASK_ALWAYS_EAGER=false`.
- Cross-process cancellation of an active engine subprocess running in a different worker relies on PostgreSQL `TestRun.status = 'cancelled'` guards; direct remote subprocess termination requires worker-side polling/control commands in a future deployment hardening pass.

---

## 13. Cross-Process Cancellation and Worker Control (Phase 4.7)

### Shared Cancellation Signal (`app/core/cache.py`)
- Keys use `cancel:test_run:<test_run_id>` with bounded TTL (`ttl_seconds=3600` default) and JSON payload (`test_run_id`, optional `execution_id`, `actor_id`, `requested_at`).
- `request_cancellation(..., require_distributed=False)` returns `True` only when written to live Redis (`False` on in-memory fallback) and raises `RuntimeError` when `require_distributed=True` and Redis is unreachable — never silently claiming remote cancellation succeeded.
- `is_cancellation_requested()` and `clear_cancellation_signal()` ignore signals scoped to a different `execution_id`, preventing stale signals from cancelling or clearing newer executions.

### Worker Cancellation Watcher (`app/services/execution_orchestration_service.py`)
- During active engine execution, `ExecutionOrchestrationService` runs a lightweight daemon watcher thread (`cancel-watch-<id>`) polling `cache.is_cancellation_requested(run_id, execution_id=...)` every `cancel_poll_interval_seconds` (default `0.5s`, bounded `>= 0.05s`) with zero PostgreSQL queries per tick.
- When cancellation is observed, the watcher immediately invokes `self._execution_manager.cancel(test_run_id, engine_types=required_engines)`, delegating to `LocustExecutionEngine` and `PlaywrightExecutionEngine` bounded graceful-termination paths.
- On completion/failure/timeout/cancellation, the watcher stops cleanly (`stop_event.set(); join(timeout=1.0)`) and clears the signal scoped to `execution_id` (only when no lingering worker remains).
- `cancel_test_run()` persists `TestRun.status = "cancelled"` FIRST, publishes the shared signal, records `signal_redis_backed` accurately in `CancellationOutcome` and audit logs, and remains idempotent.

### Reconciliation Cleanup (`app/services/execution_reconciliation_service.py`)
- `ExecutionReconciliationService` detects `stale_cancel_signal` when a cancellation signal remains on a terminal `TestRun` with no active lock or lingering worker, clearing it cleanly while preserving terminal status and persisted `TestResult` rows.

### Verified vs. Unverified Status
- **Verified**: Signal TTL scoping, stale `execution_id` isolation, fail-closed `require_distributed=True`, watcher cancellation forwarding to Locust & Playwright engines, idempotent cancellation, honest `signal_redis_backed` reporting, and reconciliation cleanup (`tests/test_cross_process_cancellation.py`).
- **Not Verified (Explicitly Skipped)**: Live Redis cross-process signal visibility (`test_real_redis_cross_process_cancellation_signal`) requires a running Redis server, which is offline in this environment.

---

## 14. End-to-End Execution Lifecycle Verification (Phase 4.8)

### Complete Verified Flow (`tests/test_execution_e2e.py`)
`API Request -> Celery Dispatch -> ExecutionOrchestrationService -> ExecutionManager -> Locust / Playwright (real offline subprocesses) -> ResultProcessingService -> PostgreSQL/SQLite Persistence -> Evidence Retrieval API -> Deletion -> ExecutionReconciliationService`.

### Verified End-to-End Scenarios
1. **API Auth, Idempotency, Queued Cancellation & Broker Failure**: Verifies JWT auth, cross-user 403 isolation, `Idempotency-Key` replay returning the identical `TestRun` and `job_id`, `GET /api/v1/jobs/{job_id}`, idempotent queued cancellation preventing late Celery task execution, and immediate `TestRun` failure (`503`) on broker outage.
2. **Real Offline Locust Subprocess E2E**: Launches `tests/locust_test_harness.py` through `ExecutionOrchestrationService`, persists `TestResult` and `PerformanceMetric` rows, verifies `GET /api/v1/test-runs/{id}/results`, and verifies reconciliation syncs stale `JobStore` state without altering `completed`.
3. **Real Offline Playwright Chromium E2E & Evidence Retrieval API**: Launches `tests/playwright_test_harness.py` executing `navigate`, `fill`, `click`, `assert_text`, `screenshot`, and `dom_snapshot` (with `DomSnapshotConfig.sensitive_patterns`), persists `Evidence` rows, verifies owner listing/metadata/binary PNG download/sanitized DOM snapshot download, rejects cross-user access (`403` list, `404` metadata), and verifies deletion (`DELETE /api/v1/evidence/{id}` followed by `404`).
4. **Real Offline Multi-Engine E2E (Locust + Playwright)**: Executes both engines sequentially in a single `TestRun`, verifying task partitioning, combined `TestResult` + `PerformanceMetric` + `Evidence` persistence, and `completed` status.

### Remaining Limitations
- Multi-engine execution inside `ExecutionManager` runs engines **sequentially** in deterministic order (not concurrently).
- Live Redis (`127.0.0.1:6379`) and multi-process Celery broker/worker integration tests remain explicitly skipped in this workspace until a Redis server is started.
- AI defect analysis, report generation, frontend UI, distributed Locust workers, and Celery Beat scheduling remain out of scope through Phase 4.8.

---

## 15. Execution Analytics and Performance Intelligence Foundation (Phase 4.9)

### Read-Only Deterministic Service (`app/services/execution_analytics_service.py`, `app/schemas/analytics.py`)
`ExecutionAnalyticsService` transforms persisted `TestRun`, `TestResult`, and `PerformanceMetric` rows into structured analytics without mutating database state and without invoking AI models.

### Aggregation Rules & Data Integrity
- **Missing Metrics Stay `None`**: Unpersisted metrics are never silently zeroed; `ExecutionSummaryAnalyticsOut` explicitly returns `metrics_available` and `metrics_unavailable`.
- **Duplicate Metric Protection**: Metrics are deduplicated by `(metric_name, canonical JSON labels)` keeping the latest `recorded_at`, reporting `duplicate_metrics_ignored`.
- **Unit Consistency**: Durations in `s`/`us` are normalized to `ms`; rates in `ratio` or `percent` are normalized to percentage (`0–100`).
- **Percentiles**: Uses persisted canonical `median_response_time`, `p95_response_time`, `p99_response_time` metrics first, falling back to linear-interpolated percentiles strictly from observed `TestResult.actual_value` durations when present.
- **Explicit Endpoint Attribution**: Endpoint analytics read strictly from explicit `endpoint`/`path`/`route`/`url` labels/fields — never guessed from unrelated workflow metadata.
- **Bounded Queries**: Scans are capped (`_MAX_SCAN_ROWS = 50000`) and paginated via `page`/`page_size`.

### Deterministic Bottleneck Rules (`BottleneckThresholds`)
- `high_response_time` (`avg_response_time > high_avg_response_time_ms`, default `1000.0 ms`)
- `high_p95_latency` (`p95_response_time > high_p95_response_time_ms`, default `2000.0 ms`)
- `high_failure_rate` (`failure_rate > high_failure_rate_percent`, default `5.0%`)
- `high_latency_variation` (`max_response_time / avg_response_time > high_latency_variation_ratio`, default `3.0x`)
- `slow_workflow_step` (`step duration > slow_step_duration_ms`, default `2000.0 ms`)
Every bottleneck records `category`, `severity` (`low`/`medium`/`high`/`critical`), `measured_value`, `unit`, `threshold`, `affected_target`, and `supporting_metric_ids`. Missing measurements are reported in `insufficient_data_metrics` rather than labeled bottlenecks.

### Analytics API Endpoints (`app/api/v1/analytics.py`)
All endpoints require JWT authentication and enforce project ownership via `TestRunService.get_run_or_403`:
- `GET /api/v1/test-runs/{test_run_id}/analytics/summary`
- `GET /api/v1/test-runs/{test_run_id}/analytics/workflows` (paginated)
- `GET /api/v1/test-runs/{test_run_id}/analytics/endpoints` (paginated)
- `GET /api/v1/test-runs/{test_run_id}/analytics/bottlenecks` (configurable threshold query params + `severity` filter)

### Known Limitations
- Current `locust_worker.py` emits run-level summary metrics unless per-endpoint labels are persisted; when endpoint labels are absent, `/analytics/endpoints` honestly returns an empty list with an explanatory message.
- AI defect analysis, AI recommendations, report generation, and frontend dashboards remain out of scope in Phase 4.9.

---

## 16. Historical Execution Comparison & Regression Detection (Phase 4.10)

### Architecture (`app/services/execution_comparison_service.py`, `app/schemas/analytics.py`)
`ExecutionComparisonService` compares two existing `TestRun`s in the same project directly on top of Phase 4.9's `ExecutionAnalyticsService.get_summary()` — inheriting metric deduplication, unit normalization (`s`/`us` → `ms`, `ratio` → `percent`), and observed-duration percentile fallbacks without duplicating extraction logic or modifying stored rows.

### Comparison Rules & Regression Detection
- **Project Ownership & Isolation**: Both runs are authorized via `TestRunService.get_run_or_403`, and `current_run.project_id != baseline_run.project_id` is rejected with `ValidationDomainError("CROSS_PROJECT_COMPARISON")`.
- **Missing & Zero Baselines**: Missing metrics on either side stay `insufficient_data` (never zeroed). Zero baselines return `percentage_diff=None` to prevent division by zero.
- **Polarity & Strict Thresholds (`RegressionThresholds`)**:
  - Latency / duration (`avg`, `median`, `p95`, `p99`, `min`, `max`, `execution_duration_ms`): lower is better; percent delta (`default: response_time_increase_percent=10.0`, `p95_increase_percent=10.0`).
  - Throughput (`requests_per_second`): higher is better; percent delta (`default: throughput_decrease_percent=10.0`).
  - Failure / success rates (`request_failure_rate`, `request_success_rate`): percentage-point delta (`default: failure_rate_increase_percent=1.0`).
  - Functional failures (`failed_requests`, `failed_steps`): count delta (`default: functional_failure_increase_count=0`).
  - Neutral metrics (`total_requests`, `passed_steps`): delta reported without regression labeling.
- **Evidence-Only Explanations**: Non-completed runs emit explicit `warnings`; findings describe only observed deltas and configured thresholds without claiming root cause.

### API Endpoints (`app/api/v1/analytics.py`)
- `GET /api/v1/test-runs/{test_run_id}/comparisons/{baseline_run_id}`
- `GET /api/v1/test-runs/{test_run_id}/regressions/{baseline_run_id}` (supports optional `severity` filter and threshold query overrides)

### Known Limitations
- Comparisons operate on run-level summary metrics (per-endpoint and per-workflow historical diffing can be added later without changing this contract).
- AI-based root-cause regression analysis, report generation, and frontend dashboards remain out of scope in Phase 4.10.

---

## 17. Execution Intelligence & Report Integration (Phase 4.11)

### Architecture (`app/services/report_intelligence_service.py`, `app/workers/tasks.py`)
`ReportIntelligenceService` composes existing deterministic services without duplicating calculations or adding database migrations:
- `ExecutionAnalyticsService` (`get_summary`, `get_workflow_analytics`, `get_endpoint_analytics`, `detect_bottlenecks`)
- `ExecutionComparisonService` (`compare_runs`, when optional `baseline_run_id` is supplied)

### AI vs. Deterministic Responsibilities
- **Deterministic first:** `generate_report_task` computes `ReportIntelligenceOut` before invoking `build_reporting_graph()`. Calculated metrics, bottlenecks, and regressions are passed as read-only structured input; AI cannot invent metrics or mutate calculated values.
- **Graceful AI failure:** If the AI reporting graph fails or errors, `ai_narrative_status` is set to `"skipped"`/`"failed"` while the complete deterministic intelligence bundle is still persisted in the job result.
- **Backward compatibility:** The existing `Report` SQLAlchemy table and `ReportOut` DTO are completely unchanged; legacy reports remain valid and can be queried via `GET /api/v1/reports/{report_id}/intelligence`.

### API Changes (`app/api/v1/test_runs_reports.py`, `app/schemas/execution_reports.py`)
- `POST /api/v1/test-runs/{test_run_id}/reports` — `ReportCreateRequest` now accepts optional `baseline_run_id`, `bottleneck_thresholds`, and `regression_thresholds`. Cross-project baselines are rejected with `422 CROSS_PROJECT_COMPARISON` before enqueueing.
- `GET /api/v1/reports/{report_id}/intelligence` — Authenticated, ownership-protected endpoint returning `ReportIntelligenceOut` (supports optional `baseline_run_id` query parameter).

### Known Limitations
- Report storage metadata (`storage_path`) remains unchanged; intelligence bundles are returned dynamically from persisted execution rows and included inside the `generate_report_task` `JobStore` output.
- No frontend report viewer or external PDF/HTML rendering engine was added in Phase 4.11.

---

## 18. Persistent Report Intelligence Storage (Phase 4.12)

### Database Design & Migration (`alembic/versions/0005_report_intelligence_snapshot.py`, `app/models/Report.py`)
Extended the existing `reports` table with three nullable columns and a uniqueness constraint (zero extra tables, zero destructive changes):
- `intelligence_snapshot` (`JSON().with_variant(postgresql.JSONB(), "postgresql")`, nullable) — validated `ReportIntelligenceOut` payload.
- `intelligence_schema_version` (`VARCHAR(20)`, nullable) — explicit schema version (currently `"1.0"`).
- `intelligence_generated_at` (`DateTime(timezone=True)`, nullable) — UTC snapshot generation timestamp.
- `uq_reports_run_storage_path` — unique `(test_run_id, storage_path)` preventing duplicate `Report` rows during Celery retries.

### Persistence, Retry Deduplication & Versioning (`app/services/report_intelligence_service.py`, `app/workers/tasks.py`)
- `generate_report_task` checks `ReportRepository.get_by_run_and_storage_path()` first; if a report already holds a persisted snapshot, retries return the stored bundle (`deduplicated=True`) without duplicating rows or recalculating metrics.
- `validate_snapshot_for_persistence()` enforces `SUPPORTED_INTELLIGENCE_SCHEMA_VERSIONS` (`{"1.0"}`), stamps `schema_version` and UTC `generated_at`, and validates against `ReportIntelligenceOut` before committing.
- AI narrative failures still persist valid deterministic intelligence with `ai_narrative_status="skipped"`.

### Retrieval API & Backward Compatibility (`app/api/v1/test_runs_reports.py`, `app/schemas/execution_reports.py`)
- `GET /api/v1/reports/{report_id}/intelligence` reads **only** the persisted database snapshot via `ReportIntelligenceService.load_persisted_snapshot()` (independent of `JobStore`, never recalculating analytics).
- Legacy reports without a snapshot remain valid in `ReportOut` (`has_intelligence=False`) and return `404 INTELLIGENCE_NOT_AVAILABLE` on `/intelligence`.
- Unsupported schema versions and corrupted payloads return explicit `422` errors (`UNSUPPORTED_INTELLIGENCE_SCHEMA`, `CORRUPTED_INTELLIGENCE_SNAPSHOT`).
- Copies are validated on read (`copy.deepcopy`) so retrieval cannot mutate ORM-tracked snapshots.

### Verification Status & Known Limitations
- Migration `0005_report_intelligence` upgrade, JSONB column check, downgrade to `0004_evidence_metadata`, and re-upgrade to `head` are verified against an isolated temporary PostgreSQL database (`tests/test_postgresql_report_intelligence_migration.py`).
- No frontend report viewer or PDF/HTML rendering engine was added in Phase 4.12.

---

## 19. Report Document Generation & Export (Phase 4.13)

### Database Model & Migration (`app/models/ReportExport.py`, `alembic/versions/0006_report_exports.py`)
Created the `report_exports` table (`export_id`, `report_id` FK `ON DELETE CASCADE`, `export_format` in `pdf`/`html`, `storage_path`, `mime_type`, `file_size_bytes >= 0`, `status` in `queued`/`running`/`completed`/`failed`, `error_category`, `created_at`, `completed_at`, unique `(report_id, export_format)` preventing duplicate exports).

### Document Renderers & Private Storage (`app/services/report_export_service.py`)
- **PDF Renderer (`render_pdf_report`)**: Built on `reportlab 5.1.3` with multi-page `repeatRows=1` tables, page numbers, UTC timestamps, XML escaping for all dynamic text, and graceful handling of missing/legacy sections.
- **Standalone HTML Renderer (`render_html_report`)**: Responsive single-file HTML with inline CSS, zero external JS/CDN dependencies, severity badges, and strict `html.escape(..., quote=True)` XSS protection on every dynamic value.
- **Private Storage (`LocalReportExportStore`)**: Separate root (`storage/report_exports`), server-generated filenames (`<report_hex>/export_<export_hex>.<ext>`), atomic temp-file writes with `os.replace`, path-traversal rejection (`is_relative_to`), configurable `max_bytes` (default `25 MiB`), and cleanup on failure.
- **Snapshot Integrity**: Reads **only** persisted `Report.intelligence_snapshot` via `ReportIntelligenceService.load_persisted_snapshot()` — never recalculates historical analytics during export.

### API Endpoints & Celery Processing (`app/api/v1/test_runs_reports.py`, `app/workers/tasks.py`)
- `POST /api/v1/reports/{report_id}/exports/pdf` (`202 Accepted`, idempotent)
- `POST /api/v1/reports/{report_id}/exports/html` (`202 Accepted`, idempotent)
- `GET /api/v1/reports/{report_id}/exports`
- `GET /api/v1/reports/{report_id}/exports/{export_id}/download` (private streaming download with `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`; cross-project/IDOR rejected).
- Asynchronous rendering runs in `export_report_task` (`testpilot.export_report`) with JSON-only arguments and `JobStore` status tracking.

### Known Limitations
- Export storage uses the local private filesystem backend (ready to be swapped for S3/object storage behind the same interface).
- No React frontend export viewer was added in Phase 4.13.

---

## 20. Report Export Lifecycle & Storage Reliability (Phase 4.14)

### Lifecycle States & Migration (`app/models/ReportExport.py`, `alembic/versions/0007_report_export_lifecycle.py`)
Extended `report_exports` with nullable `expired_at` (`DateTime(timezone=True)`) and expanded `ck_report_exports_status` to `('queued', 'running', 'completed', 'failed', 'expired', 'deleted')`. Failed, expired, and deleted exports can be regenerated in place via `request_export()` without creating duplicate rows or overwriting active/completed exports.

### Retention Configuration (`app/core/config.py`)
- `report_export_root_dir` (optional override; defaults to `storage/report_exports`)
- `report_export_retention_days` (default `30`, UTC cutoff, `0` disables age expiration)
- `report_export_cleanup_enabled` (default `True`)
- `report_export_cleanup_batch_size` (default `100`, bounded `1..1000`)

### Safe Deletion Strategy & API (`app/services/report_export_service.py`, `app/api/v1/test_runs_reports.py`)
- `DELETE /api/v1/reports/{report_id}/exports/{export_id}` requires JWT + writer role + report ownership (cross-project/viewer rejected; IDOR returns `404`).
- Active exports (`queued`/`running`) are protected (`409 EXPORT_ACTIVE`).
- Two-phase deletion validates path containment first, commits `status="deleted"` and clears `storage_path=None` in PostgreSQL **before** deleting the file (so downloads immediately stop), and flags `orphan_pending_cleanup=True` if filesystem deletion fails. Repeated deletion requests are idempotent. Original `Report` and `Evidence` records are never deleted.

### Reconciliation & Celery Cleanup (`ReportExportLifecycleService`, `cleanup_report_exports_task`)
- Bounded batch reconciliation detects `missing_artifact`, `size_mismatch`, `invalid_path`, `unsupported_format_or_mime`, `stale_queued` (`>= 300s`), `stale_running` (`>= 900s`), `expired_export`, and `orphan_artifact` (never deleting uncertain orphan files automatically).
- Supports `dry_run=True`, per-record exception isolation, ownership-aware distributed locking (`lock:report_export_cleanup`), and fail-closed `require_distributed_lock=True`.
- Celery Beat scheduling is intentionally not configured in Phase 4.14.

---

## 21. Distributed Infrastructure Reliability & Operations (Phase 4.15)

### Required Existing Environment Variables (`app/core/config.py`)
- `DATABASE_URL` — PostgreSQL connection string (authoritative source of truth).
- `REDIS_URL` — Shared Redis URL for `CacheBackend`, distributed locks, cancellation signals, and `JobStore`.
- `CELERY_BROKER_URL` / `CELERY_RESULT_BACKEND` — Redis broker and backend for asynchronous task delivery.
- `CELERY_TASK_ALWAYS_EAGER` — Must be `false` in multi-worker staging/production.
- `CELERY_TASK_TIME_LIMIT` — Bounded task execution limit (also governs cleanup lock TTL floor).
- `EVIDENCE_ROOT_DIR`, `EVIDENCE_RETENTION_DAYS`, `EVIDENCE_CLEANUP_ENABLED`, `EVIDENCE_CLEANUP_BATCH_SIZE`
- `REPORT_EXPORT_ROOT_DIR`, `REPORT_EXPORT_RETENTION_DAYS`, `REPORT_EXPORT_CLEANUP_ENABLED`, `REPORT_EXPORT_CLEANUP_BATCH_SIZE`

### Worker Startup & Health Expectations
- Start isolated Celery worker: `python -m celery -A app.workers.celery_app:celery_app worker --pool=solo --loglevel=info` (Windows-compatible; prefork supported on Linux).
- API liveness: `GET /api/v1/health` (exposes no secrets or internal state).
- Background jobs: `GET /api/v1/jobs/{job_id}` (authenticated).

### Integration Test Separation (`pytest.ini`)
- Custom marker `integration` is registered in `pytest.ini`.
- Run non-Redis tests only: `pytest -m "not integration"`
- Run live Redis/Celery broker tests (requires live Redis server): `pytest -m integration`
- Live integration tests use isolated Redis DBs (`TEST_REDIS_URL` DB `15`, `TEST_CELERY_BROKER_URL` DB `14`), unique key prefixes cleaned via `SCAN`+`DELETE` (never `FLUSHALL`/`FLUSHDB`), and unique queues (`testpilot.it.<hex>`).

### Verified vs. Unverified Status in This Workspace
- **Verified**: PostgreSQL 18.0 (including multi-process atomic `queued -> running` exclusivity, cancellation-vs-stale-fail races, migrations `0004`–`0007`), offline Locust & Playwright Chromium E2E, JSON-serializability & retry deduplication of `generate_report_task` / `export_report_task` / `cleanup_report_exports_task` / `cleanup_evidence_task`, concurrent lock skip, session cleanup on failure, and fail-closed `require_distributed_lock=True`.
- **Unverified (Explicitly Skipped — 7 `@pytest.mark.integration` tests)**: Live Redis (`127.0.0.1:6379`) and Docker Desktop Linux Engine (`dockerDesktopLinuxEngine`) are not running in this environment. Start Redis (e.g., `docker run --rm -p 6379:6379 redis:7-alpine`) and run `pytest -m integration -v` to complete live broker verification.

---

## 22. Execution Engine Resilience & Capacity Validation (Phase 4.16)

### Live Redis & Celery Resolution (Phase 4.15.1)
- Upgraded `redis` from `5.3.1` to `6.4.0` (`requirements.txt`: `redis>=6.1.0`) to satisfy `celery==5.7.0`/`kombu==5.7.0`.
- Added `include=["app.workers.tasks"]` in `app/workers/celery_app.py` so standalone Celery workers register all TestPilot tasks.
- All **7 `@pytest.mark.integration` tests** (live Redis multi-process locks, atomic `claim_active_job`, Lua ownership, cross-process cancellation signals, cleanup locks, and two-worker Celery broker JSON delivery) **PASSED** (`7 passed, 0 skipped`).

### Benchmark Environment (`benchmarks/run_capacity_benchmarks.py`)
- **Host**: Windows 11 (`10.0.26300`), `8` logical CPUs, Python `3.12.0`, Locust `2.48.0`, Playwright Chromium headless.
- **Workloads**: Strictly offline harnesses (`tests/locust_test_harness.py` with `5 ms` simulated delay; `tests/playwright_test_harness.py`). Zero external/public network traffic.

### Measured Offline Locust Capacity (2s duration per tier)
| Virtual Users | Total Requests | Failed | RPS | Avg Latency (ms) | Max Latency (ms) | Wall Time (s) | Forced Term |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 10 | 365 | 0 | 96.71 | 14.56 | 82.50 | 17.91 | No |
| 25 | 951 | 0 | 306.33 | 18.04 | 1,092.89 | 16.73 | No |
| 50 | 1,696 | 0 | 556.36 | 30.13 | 1,018.33 | 14.49 | No |
| 100 | 2,953 | 0 | 1,000.08 | 27.56 | 887.06 | 12.70 | No |
| 250 | 3,211 | 0 | 975.72 | 106.00 | 1,110.33 | 12.98 | No |

*Observed bottleneck*: Single-process gevent worker throughput peaks around `1,000 RPS` at `100 VUs`; at `250 VUs` RPS plateaus (`975.72`) and average latency rises `3.8x` (`27.56 → 106.00 ms`). `500 VUs` was **not benchmarked** and is **not claimed as supported** on a single process.

### Measured Offline Playwright Chromium Lifecycle
| Contexts | Steps Executed | Screenshots | Wall Time (s) | Forced Term |
| --- | --- | --- | --- | --- |
| 1 | 5 | 1 | 6.67 | No |
| 3 | 15 | 3 | 8.22 | No |

### Sustained Execution (3 Consecutive 25-VU Offline Locust Runs)
- Iteration 1: `947 reqs`, `313.82 RPS`, avg `22.36 ms`, wall `12.25 s`, 0 failures.
- Iteration 2: `975 reqs`, `313.27 RPS`, avg `18.49 ms`, wall `12.29 s`, 0 failures.
- Iteration 3: `955 reqs`, `331.84 RPS`, avg `22.82 ms`, wall `12.11 s`, 0 failures.

### Remaining Limitations & Risks
- Real-network HTTP latency and real target-app load are not represented by the offline in-memory adapter.
- P95/P99 latency percentiles are not yet emitted by `locust_worker.py` (avg/min/max and throughput are measured).
- Shared global Python environment carries a `redis` version conflict with an unrelated package (`pds-sentinel-ai 0.1.0` expects `redis<6.0.0`); use isolated virtualenvs per project.



