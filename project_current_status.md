# TestPilot AI — Current Project Status Report

**Last Updated:** 2026-12-14  
**Project Type:** Autonomous Multi-Agent Application Testing & Reliability Platform  
**Active Stage Progress:** Stages 1–7 Implemented/Documented, Stage 8 UI/UX Specs Drafted (`8.1`–`8.9`), Execution Engine Phases `1.1`–`3.3` Implemented & Verified (`Locust` + `Playwright` Process-Isolated Runners), Worker/Persistence Wiring (`3.4`+) & Stage 8–10 Frontend/Distributed Execution Pending

---

## 1. Summary of Completed Features

### A. Software Architecture & Design Specifications
- **Stage 1 — Requirements Engineering:** Functional/non-functional requirements, initial 10–500 virtual-user simulation scope, and SRS documentation (`TESTPILOT_AI_STAGE_1_REQUIREMENTS_ENGINEERING.md`).
- **Stage 3 — Software Architecture:** 9 logical software modules (`M1` Presentation through `M9` Data Management), architectural decision records (`ADR-001` to `ADR-007`), and replaceable engine boundaries (`STAGE_3_SOFTWARE_ARCHITECTURE.md`, `STAGE_3_ARCHITECTURE_DECISIONS_AND_DIAGRAMS.md`).
- **Stage 4 — Reconciled UML Design:** Full domain Class diagram, Component diagram mapping Stage 3 modules to Stage 6 engines, Sequence diagrams (autonomous lifecycle, SSRF-guarded exploration vs. API discovery, concurrency root-cause correlation), and Activity state diagram (`TESTPILOT_AI_STAGE_4_UML_DESIGN.md`).
- **Stage 6 — Module-Level Design:** Detailed specifications for AI Agent state, Simulation Engine user allocation formulas, hybrid Locust + Playwright Testing Engine, Result Processing pipeline, and Reporting (`testpilot_ai_module_level_design(Stage 6).md`).
- **Stage 8 — UI/UX Design Specifications:** Substage design baselines `8.1` through `8.9` (`TESTPILOT_AI_STAGE_8_1_UI_UX_REQUIREMENTS_AND_SCOPE.md` through `TESTPILOT_AI_STAGE_8_9_UI_UX_VALIDATION.md`) plus `DESIGN_PLAN.md`.

### B. Database Persistence Layer (Stage 5)
- **20 Normalized SQLAlchemy 2.x ORM Models** mapped cleanly to PostgreSQL with UUID primary keys, strict foreign keys, check constraints, unique constraints, and lookup indexes.
- **Reconciled Domain Decisions Enforced in Schema:**
  - Independent `TargetApplication` registration (`1 TargetApplication -> N Projects`, `1 Project -> Exactly 1 TargetApplication`).
  - Workflow versioning (`Workflow` -> `WorkflowVersion` -> `WorkflowExecution`) ensuring exact step reproducibility.
  - Immutable historical execution snapshots (`TestRun.configuration_snapshot`, `SimulationTask.workflow_snapshot`).
  - M:N traceability & correlation (`RequirementWorkflow`, `PersonaWorkflow`, `DefectTestResult`) and `Evidence` attribution to originating `TestResult` and optional `Defect`.
- **Alembic Migrations:** Applied cleanly up to `0003_stage7_updates (head)` on local PostgreSQL `testpilot_ai`.

### C. Backend REST API, Security & Multi-Provider AI Gateway (Stage 7)
- **27 REST API Endpoints (`/api/v1`)** with OpenAPI (`/openapi.json`), Swagger UI (`/docs`), and ReDoc (`/redoc`), enforcing standardized `{success, message, data}` / `{success, error, request_id}` envelopes.
- **Authentication & Authorization:** Argon2id password hashing (`argon2-cffi`), short-lived JWT access tokens + rotating refresh tokens (`PyJWT`), Redis-backed token revocation on logout, RBAC (`admin`, `developer`, `viewer`), and per-resource ownership validation.
- **Security & Operational Hardening:**
  - SSRF validation (`validate_target_url`) rejecting non-HTTP schemes, `localhost`, `.local`/`.internal`, IPv4/IPv6 private/loopback/link-local/multicast ranges, and DNS rebinding.
  - Payload size enforcement (`413 PAYLOAD_TOO_LARGE`), shared Redis-backed rate limiting (`429` + `Retry-After`), `Idempotency-Key` deduplication on creation/dispatch routes, `X-Request-ID`/`X-Correlation-ID` propagation, and `structlog` logging with secret/API-key redaction.
- **Provider-Independent Multi-Provider AI Gateway (`OpenRouter`, `Groq`, `Sarvam AI`):**
  - Centralized `AIGateway` interface (`generate`, `generate_structured`, `stream`) decoupling all 7 AI agents from direct LLM SDKs.
  - Configurable provider ordering (`AI_PROVIDER_ORDER`), model capability routing, exponential backoff + random jitter, `Retry-After` respect, per-provider circuit breaker (`CLOSED` -> `OPEN` -> `HALF_OPEN`), and safe admin telemetry (`/api/v1/admin/ai/health`).
- **LangGraph & Celery Integration:** All 7 AI agents wired into LangGraph planning and reporting graphs (`StateGraph`) and async Celery task wrappers (`202 Accepted` + `/api/v1/jobs/{job_id}`).

### D. Execution Engine Architecture, Locust & Playwright Runners (`app/execution/`, Phases 1.1–3.3)
- **Foundational Execution Interface & Coordinator (Phase 1.1):**
  - Unified `ExecutionEngine` ABC (`app/execution/base.py`), Pydantic v2 contracts (`ExecutionRequest`, `EngineTaskSpec`, `ExecutionResult`, `EngineExecutionResult`, `StepOutcome`, `MetricSample`, `EvidenceRef`, `ExecutionStatus`, `StepStatus`), typed exception hierarchy (`app/execution/exceptions.py`), and `ExecutionManager` multi-engine registry, validation, cancellation forwarding, and aggregation (`app/execution/manager.py`).
- **Process-Isolated Locust API Load Engine (Phases 1.2, 2.1, 2.2, 2.3):**
  - Parent adapter (`app/execution/locust_engine.py`) validates target SSRF/origin rules, request methods, workflow parameters, and virtual-user allocations without importing `locust` or applying `gevent` monkey-patching in FastAPI/Pytest.
  - Child worker (`app/execution/locust_worker.py`) initializes `gevent.monkey.patch_all()` before importing Locust (`2.48.0`), builds declarative `SequentialTaskSet` + `HttpUser` classes using exact `fixed_count` per-workflow allocation (never `weight`-based guessing), evaluates pure-Python assertions (`app/execution/assertions.py`), reports real spawned counts (`workflow_allocations`, `actual_spawned_virtual_users`, `allocation_verified`), and communicates via atomic JSON IPC (`--input`, `--output`, `--stop-flag`).
  - Supports ceiling vs. strict (`strict_allocation` / `locust_virtual_users`) policies, bounded execution timeouts, crash detection (`WORKER_CRASHED`), and per-`test_run_id` graceful then forced process cancellation.
- **Process-Isolated Playwright Browser Engine (Phases 3.1, 3.2, 3.3):**
  - Typed browser workflow contracts (`BrowserType`, `BrowserAction`, `LocatorStrategy`, `BrowserScreenshotConfig`, `BrowserStepSpec`) with strict `extra="forbid"` schemas blocking arbitrary JS/Python code injection and path traversal.
  - Lazy health checks (`health_check()`) inspect `playwright` metadata (`1.61.0`) and `browsers.json` OS binary directories without importing `playwright` in the parent process (`PLAYWRIGHT_PACKAGE_MISSING`, `BROWSER_BINARY_MISSING`, `BROWSER_LAUNCH_FAILED`, `CONTEXT_CREATION_FAILED`).
  - Child worker (`app/execution/playwright_worker.py`) launches one isolated headless browser (`chromium` verified locally; `firefox`/`webkit` supported when binaries installed), creates independent `BrowserContext` + `Page` instances (zero shared cookies, `localStorage`, or `sessionStorage`), and executes `navigate`, `click`, `fill`, `select`, `check`, `uncheck`, and `wait_for_element` across all 7 locator strategies (`css`, `xpath`, `text`, `role`, `label`, `placeholder`, `test_id`) in ascending `step_order`.
  - Enforces SSRF & same-origin `navigate` validation before `page.goto()`, secret redaction, `stop_on_failure` (default) / `continue_on_failure` policies, step timestamps/durations (`StepOutcome`), per-`test_run_id` cancellation, and full context/page/browser teardown.

---

## 2. Current Backend and Frontend Implementation

### Backend (`app/`) — Implemented & Verified
| Layer | Location | Implemented Responsibilities |
|---|---|---|
| **App Entry & Middleware** | `app/main.py`, `app/core/middleware.py` | FastAPI app initialization, CORS allowlist, `X-Request-ID`/`X-Correlation-ID`, payload limits (`413`), audit logging. |
| **Config & Cache** | `app/core/config.py`, `app/core/cache.py`, `app/core/logging.py` | `pydantic-settings` `.env` loading, Redis client with in-memory TTL fallback for offline tests, `structlog` secret-redacting JSON logger. |
| **Security & Errors** | `app/core/security.py`, `app/core/exceptions.py` | Argon2id hashing, JWT validation/revocation, SSRF + DNS checks, global HTTP/validation/SQLAlchemy error handlers. |
| **Database & ORM** | `app/db/`, `app/models/`, `alembic/` | SQLAlchemy 2.x engine/sessions (`pool_size=10`), 20 relational models, 3 applied Alembic migrations. |
| **Repositories & Services** | `app/repositories/`, `app/services/` | Parameterized queries, whitelisted sorting/filtering/pagination, RBAC & ownership rules, immutable run snapshots. |
| **REST API & Schemas** | `app/api/v1/`, `app/api/deps.py`, `app/schemas/` | 27 versioned endpoints across 6 router modules + Pydantic v2 validation contracts. |
| **AI Gateway & LangGraph** | `app/ai/gateway/`, `app/ai/agents.py`, `app/ai/langgraph_pipeline.py` | OpenRouter, Groq, and Sarvam AI adapters; circuit breaker & fallback router; all 7 agents & LangGraph `StateGraph` pipelines. |
| **Execution Engines (`Locust` + `Playwright`)** | `app/execution/` | Unified `ExecutionEngine`/`ExecutionManager`, Pydantic contracts, Locust process-isolated runner with exact `fixed_count` allocation, and Playwright process-isolated browser runner (`navigate`, `click`, `fill`, `select`, `check`, `uncheck`, `wait_for_element`). |
| **Background Workers** | `app/workers/` | Celery app (`celery_app.py`), non-blocking `JobStore` dispatcher (`dispatcher.py`), async tasks (`tasks.py`; `execute_test_run_task` pending integration with `ExecutionManager`). |

### Frontend — Design Specifications & Static HTML Trackers Only
- **Implemented:** Design plan (`DESIGN_PLAN.md`), interactive milestone/stage tracker HTML files (`index.html`, `stage1.html`, `testpilot-redesigned.html`), and full Stage 8 UI/UX markdown specifications (`TESTPILOT_AI_STAGE_8_1` through `8_9`).
- **Not Yet Implemented:** No React workspace (`frontend/`, `package.json`, TypeScript/JS components, routing, or API integration hooks) has been created yet.

---

## 3. Complete Folder Structure

```text
Testpilot Ai/
├── alembic/
│   ├── env.py
│   └── versions/
│       ├── 0001_initial_schema.py             # Initial 17 relational tables
│       ├── 0002_reconciled_schema.py          # App/Project decoupling, WorkflowVersion/Execution, DefectTestResult
│       └── 0003_stage7_updates.py             # RBAC roles ('developer', 'viewer') & virtual_users (1..500)
├── app/
│   ├── __init__.py
│   ├── main.py                                # FastAPI application factory & OpenAPI config
│   ├── ai/
│   │   ├── __init__.py
│   │   ├── agents.py                          # All 7 TestPilot AI agent classes + Pydantic output contracts
│   │   ├── langgraph_pipeline.py              # Planning (5-agent) & Reporting (2-agent) StateGraphs
│   │   └── gateway/
│   │       ├── __init__.py
│   │       ├── base.py                        # Abstract BaseProviderAdapter
│   │       ├── circuit_breaker.py             # Per-provider CLOSED / OPEN / HALF_OPEN circuit breaker
│   │       ├── exceptions.py                  # Retryable vs. permanent gateway error taxonomy
│   │       ├── models.py                      # ModelConfig, LLMRequest, LLMResponse, ProviderHealthStatus
│   │       ├── router.py                      # Central AIGateway capability, retry & fallback router
│   │       └── adapters/
│   │           ├── __init__.py
│   │           ├── http_base.py               # Shared httpx async client, JSON extraction & error mapping
│   │           ├── openrouter.py              # OpenRouter chat completions adapter
│   │           ├── groq.py                    # Groq adapter with unsupported-field sanitization
│   │           └── sarvam.py                  # Sarvam AI adapter (api-subscription-key + JSON prompt fallback)
│   ├── api/
│   │   ├── __init__.py
│   │   ├── deps.py                            # DB session, Bearer JWT auth, RBAC, rate limiter, idempotency
│   │   └── v1/
│   │       ├── __init__.py
│   │       ├── auth.py                        # Register, login, refresh, logout, profile, admin role update
│   │       ├── applications.py                # TargetApplication registration & listing
│   │       ├── projects.py                    # Project CRUD (1 Project -> 1 TargetApplication)
│   │       ├── requirements_personas_workflows.py  # Async requirement analysis, personas, workflows (approve/reject), test configs
│   │       ├── test_runs_reports.py           # Async test runs, cancel, results, async reports
│   │       └── jobs_admin.py                  # Async job polling, public health, admin AI telemetry
│   ├── core/
│   │   ├── __init__.py
│   │   ├── cache.py                           # Redis CacheBackend (+ memory fallback), RateLimiter, IdempotencyStore, JobStore
│   │   ├── config.py                          # Pydantic Settings configuration
│   │   ├── exceptions.py                      # Domain exceptions & standardized JSON error handlers
│   │   ├── logging.py                         # Structlog contextvars + API key/token redaction
│   │   ├── middleware.py                      # Request ID, correlation ID, 413 payload limit, audit log
│   │   └── security.py                        # Argon2id, JWT, revocation, SSRF & DNS rebinding guards
│   ├── db/
│   │   ├── __init__.py
│   │   ├── base.py                            # SQLAlchemy DeclarativeBase
│   │   ├── config.py                          # Database URL helpers
│   │   └── session.py                         # Engine pooling & session factory
│   ├── execution/
│   │   ├── __init__.py                        # Public engine, manager, and browser/API contract exports
│   │   ├── assertions.py                      # Pure-Python HTTP response/latency assertion evaluator
│   │   ├── base.py                            # Abstract ExecutionEngine interface
│   │   ├── contracts.py                       # Pydantic v2 ExecutionRequest, BrowserStepSpec, StepOutcome, Result models
│   │   ├── exceptions.py                      # ExecutionError taxonomy (Unknown, Unavailable, InvalidConfig, Failed, Cancelled)
│   │   ├── locust_engine.py                   # Parent LocustExecutionEngine adapter & process/allocation manager
│   │   ├── locust_worker.py                   # Child Locust worker (gevent patch first, fixed_count HttpUser runner)
│   │   ├── manager.py                         # Central ExecutionManager registry, pre-flight check & result aggregator
│   │   ├── playwright_engine.py               # Parent PlaywrightExecutionEngine adapter & binary/process manager
│   │   └── playwright_worker.py               # Child Playwright browser worker (isolated contexts + 7 browser actions)
│   ├── models/                                # 20 SQLAlchemy 2.x ORM models + __init__.py
│   ├── repositories/
│   │   ├── __init__.py
│   │   ├── base.py                            # Paginated & whitelisted sorting helper
│   │   └── domain.py                          # Parameterized repositories per domain aggregate
│   ├── schemas/                               # Pydantic v2 schemas (common, auth, application, project, requirements_personas, execution_reports)
│   ├── services/
│   │   ├── __init__.py
│   │   ├── auth_service.py                    # Registration, login, token rotation, logout revocation, RBAC updates
│   │   └── platform_service.py                # Application, Project, Workflow approval, TestRun snapshot & Report logic
│   └── workers/
│       ├── __init__.py
│       ├── celery_app.py                      # Celery + Redis configuration
│       ├── dispatcher.py                      # Non-blocking async job enqueue helper
│       └── tasks.py                           # Background tasks for requirements, test runs & reports
├── detailed_workflows/                        # Architectural workflow Mermaid PNG exports
├── tests/
│   ├── conftest.py                            # Isolated SQLite :memory: (StaticPool) & FastAPI TestClient fixtures
│   ├── locust_test_harness.py                 # Offline in-memory HTTP transport harness for isolated Locust worker tests
│   ├── playwright_test_harness.py             # Offline Playwright route harness serving local HTML DOM for Chromium tests
│   ├── test_database.py                       # 16 database integrity, snapshot & constraint tests
│   ├── test_api.py                            # 6 REST API, pagination, idempotency & OpenAPI tests
│   ├── test_ai_gateway.py                     # 12 multi-provider AI gateway, circuit breaker & LangGraph tests
│   ├── test_execution_foundation.py           # 8 ExecutionEngine interface, contracts & ExecutionManager coordination tests
│   ├── test_locust_engine.py                  # 7 Locust adapter identification, health, SSRF & config validation tests
│   ├── test_locust_runner.py                  # 6 process-isolated Locust HTTP execution, stats & cancellation tests
│   ├── test_locust_process_isolation.py       # 8 Locust child PID isolation, timeout, crash & concurrent cancel tests
│   ├── test_locust_workflow_allocation.py     # 8 exact fixed_count workflow allocation, policy & SequentialTaskSet tests
│   ├── test_playwright_engine.py              # 12 Playwright contracts, lazy import, SSRF, locator & validation tests
│   ├── test_playwright_runtime.py             # 12 real Chromium launch, cookie/storage isolation, crash & timeout tests
│   ├── test_playwright_actions.py             # 6 live headless Chromium workflow action, locator, failure policy & cancel tests
│   └── test_security.py                       # 4 JWT, RBAC, SSRF, payload limit & rate-limit tests
├── .env.example                               # Safe placeholder environment template
├── .gitignore                                 # Ignores .env, secrets/, reports/, cache, test logs
├── alembic.ini
├── EXECUTION_ENGINE_ARCHITECTURE.md           # Execution Engine, Locust allocation & Playwright architecture specs
├── pytest.ini                                 # Restricts pytest discovery to tests/
├── requirements.txt
├── README.md
├── TESTPILOT_AI_STAGE_1_REQUIREMENTS_ENGINEERING.md
├── STAGE_3_SOFTWARE_ARCHITECTURE.md
├── STAGE_3_ARCHITECTURE_DECISIONS_AND_DIAGRAMS.md
├── TESTPILOT_AI_STAGE_4_UML_DESIGN.md
├── TESTPILOT_AI_STAGE_5_POSTGRESQL_SCHEMA.md
├── testpilot_ai_module_level_design(Stage 6).md
├── TESTPILOT_AI_STAGE_7_API_AND_GATEWAY.md
├── TESTPILOT_AI_STAGE_8_1_UI_UX_REQUIREMENTS_AND_SCOPE.md ... _8_9_UI_UX_VALIDATION.md
└── index.html / stage1.html / testpilot-redesigned.html / DESIGN_PLAN.md
```

---

## 4. Existing Database and API Status

### PostgreSQL Schema (`testpilot_ai` on `localhost:5432`)
- **Current Migration Head:** `0003_stage7_updates` (migrations `0001`, `0002`, and `0003` applied cleanly).
- **Live Domain Tables (20 + `alembic_version`):**
  `users`, `applications`, `projects`, `requirements`, `personas`, `workflows`, `workflow_versions`, `workflow_executions`, `requirement_workflows`, `persona_workflows`, `test_configurations`, `test_runs`, `simulation_tasks`, `test_results`, `performance_metrics`, `defects`, `defect_test_results`, `evidence`, `agent_executions`, `reports`.

### REST API Endpoints (`27` paths under `/api/v1`)
| Resource Group | Implemented Endpoints | Notes |
|---|---|---|
| **Auth** | `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `GET /auth/me`, `PATCH /auth/users/{user_id}/role` | Argon2id + JWT + token revocation + admin RBAC |
| **Applications** | `GET /applications`, `POST /applications`, `GET /applications/{application_id}` | Independent registration + SSRF guard + idempotency |
| **Projects** | `GET /projects`, `POST /projects`, `GET /projects/{project_id}`, `PATCH /projects/{project_id}`, `DELETE /projects/{project_id}` | Targets 1 `application_id`; pagination/filtering/sorting |
| **Requirements** | `POST /projects/{project_id}/requirements/analyze` (`202`), `GET /projects/{project_id}/requirements` | Async job queued via Celery/JobStore |
| **Personas** | `POST /projects/{project_id}/personas`, `GET /projects/{project_id}/personas` | Role-filtered persona retrieval |
| **Workflows** | `POST /projects/{project_id}/workflows`, `GET /projects/{project_id}/workflows`, `GET /workflows/{workflow_id}`, `POST /workflows/{workflow_id}/approve`, `POST /workflows/{workflow_id}/reject` | Creates `Workflow` + `WorkflowVersion` v1 with review gate |
| **Test Configs** | `POST /projects/{project_id}/test-configurations`, `GET /projects/{project_id}/test-configurations` | Validates `virtual_users` 1–500, bounded duration & ramp-up |
| **Test Runs** | `POST /test-runs` (`202`), `GET /test-runs`, `GET /test-runs/{test_run_id}`, `POST /test-runs/{test_run_id}/cancel`, `GET /test-runs/{test_run_id}/results` | Freezes `configuration_snapshot`; returns results, defects, metrics |
| **Reports** | `POST /test-runs/{test_run_id}/reports` (`202`), `GET /test-runs/{test_run_id}/reports`, `GET /reports/{report_id}` | Async report pipeline |
| **Jobs & Health** | `GET /jobs/{job_id}`, `GET /health`, `GET /admin/ai/health` | Public liveness + Admin-only safe AI telemetry |

---

## 5. AI Agent & Multi-Provider Gateway Implementation Status

- **Decoupled AI Gateway (`app/ai/gateway/`):**
  - Implements `OpenRouterAdapter` (Bearer + attribution headers), `GroqAdapter` (Bearer + sanitization of unsupported OpenAI parameters), and `SarvamAdapter` (`api-subscription-key` header + safe JSON prompt extraction fallback).
  - Default configured model IDs: `meta-llama/llama-3.3-70b-instruct:free` (OpenRouter), `llama-3.3-70b-versatile` (Groq), `sarvam-105b` (Sarvam AI), controlled via `AI_PRIMARY_PROVIDER` and `AI_PROVIDER_ORDER`.
  - Automatically retries with exponential backoff + jitter + `Retry-After` and fails over across providers on `429`, quota exhaustion, `5xx`, timeouts, and connection errors; halts explicitly without masking on `401/403` invalid credentials, `404` invalid model config, or `400` schema/policy errors.
  - Enforces per-provider circuit breaker (`CLOSED`, `OPEN`, `HALF_OPEN`) and tracks telemetry without logging prompt contents or API keys.
- **Seven LangGraph Agents (`app/ai/agents.py` & `app/ai/langgraph_pipeline.py`):**
  - Implemented: `RequirementAnalyzerAgent`, `ApplicationExplorerAgent`, `PersonaGeneratorAgent`, `WorkflowGeneratorAgent`, `TestCoordinatorAgent`, `ResultAnalyzerAgent`, `ReportGeneratorAgent`.
 

---

## 6. Verification & Terminal Outputs

### Alembic Migration Revision (`alembic current`)
```text
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
0003_stage7_updates (head)
```

### Automated Test Suite (`pytest -v`)
```text
============================= test session starts =============================
platform win32 -- Python 3.12.0, pytest-8.4.2, pluggy-1.6.0
rootdir: C:\Users\knith\Downloads\All_projects\Testpilot Ai
configfile: pytest.ini
testpaths: tests
collected 105 items

tests/test_ai_gateway.py                (12 tests)  PASSED  [  0% .. 11%]
tests/test_api.py                       ( 6 tests)  PASSED  [ 12% .. 17%]
tests/test_database.py                  (16 tests)  PASSED  [ 18% .. 32%]
tests/test_execution_foundation.py      ( 8 tests)  PASSED  [ 33% .. 40%]
tests/test_locust_engine.py             ( 7 tests)  PASSED  [ 40% .. 46%]
tests/test_locust_process_isolation.py  ( 8 tests)  PASSED  [ 47% .. 54%]
tests/test_locust_runner.py             ( 6 tests)  PASSED  [ 55% .. 60%]
tests/test_locust_workflow_allocation.py ( 8 tests) PASSED  [ 61% .. 67%]
tests/test_playwright_actions.py        ( 6 tests)  PASSED  [ 68% .. 73%]
tests/test_playwright_engine.py         (12 tests)  PASSED  [ 74% .. 84%]
tests/test_playwright_runtime.py        (12 tests)  PASSED  [ 85% .. 95%]
tests/test_security.py                  ( 4 tests)  PASSED  [ 96% .. 100%]

================= 105 passed, 3 warnings in 120.08s (0:02:00) =================
```

---

## 7. Pending Features and Known Problems

### Pending Features
1. **Playwright Assertions, Evidence & Result Persistence (Phase 3.4+):** Implement remaining `BrowserAction`s (`assert_visible`, `assert_text`, `screenshot`), DOM snapshots, failure evidence storage (`EvidenceRef`), and defect correlation.
2. **Celery Execution Wiring & Database Persistence Integration:** Wire `app/workers/tasks.py::execute_test_run_task()` (which currently still transitions `TestRun` from `running` to `completed` without running engines) to build `ExecutionRequest` from persisted `TestRun`/`WorkflowVersion` snapshots, execute `ExecutionManager`, and persist `TestResult`, `PerformanceMetric`, `Evidence`, and `Defect` rows + HTML/PDF report rendering.
3. **React Frontend Application (Stage 8 Implementation / Stage 10):** Build the React SPA implementing auth flows, application/project workspaces, requirement analysis monitor, workflow review/approval queue, live run telemetry charts, and evidence/report viewers.
4. **Live Runtime Services & Distributed Scale (Stage 9/10):** Configure real provider API keys (`OPENROUTER_API_KEY`, `GROQ_API_KEY`, `SARVAM_API_KEY`), production `JWT_SECRET_KEY`, live Redis + Celery worker daemon (`CELERY_TASK_ALWAYS_EAGER=false`), distributed Locust master/worker execution, Prometheus `/metrics` + Grafana dashboards, and optional `firefox`/`webkit` Playwright binary installations.

### Known Problems & Technical Debt
1. **Windows Sandbox `asyncio` & Playwright Driver Limitation:** Running `asyncio`-heavy tests (`test_ai_gateway.py`, `TestClient`) or spawning Playwright's Node driver/Chromium on Windows inside restricted network/process sandboxes stalls due to `ProactorEventLoop` loopback sockets and named-pipe restrictions; running outside the sandbox passes cleanly (`105 passed in 120.08s`).
2. **Offline Harnesses & Local Browser Binary Scope:** All 105 tests execute offline without public network traffic using SQLite `:memory:` (`StaticPool`), in-memory `CacheBackend` fallback, `httpx.MockTransport`, Locust's `locust_test_harness.py` (verified up to 50 concurrent VUs, not live 500-VU network load), and Playwright's `playwright_test_harness.py` on locally installed `chromium 1.61.0` (`firefox` and `webkit` binaries are not installed locally and report `BROWSER_BINARY_MISSING`). Live PostgreSQL API integration and live AI provider inference have not been run end-to-end yet.
3. **SSRF DNS Lookup Latency in Tests:** `validate_target_url(..., resolve_dns=True)` performs real OS DNS lookups on target hostnames (`authorized-app.example.com`) prior to worker spawn and navigation, adding ~2–3s when DNS caches miss.
4. **Legacy Root Scaffolding:** Older root utility scripts (`fix_models.py`, `test_compile.py`, `test_import.py`, `test_imports.py`, and `migrations/versions/2026_initial_schema.py`) remain in the root directory; `pytest.ini` isolates pytest discovery to `tests/` so root scripts are skipped during test runs.

---

## 8. Current Architecture & Documentation Index

```mermaid
flowchart TB
    FE["React Frontend (Planned - Stage 8/10)"] -->|HTTPS / REST + Bearer JWT| API["FastAPI Backend (/api/v1)<br/>CORS, RequestID, 413 Guard, Rate Limit, Idempotency"]
    API -->|Repositories & Services| DB[("PostgreSQL 16+<br/>20 Relational Tables")]
    API -->|202 Async Dispatch| QUEUE["Celery + Redis Broker"]
    QUEUE --> ORCH["Test Execution & LangGraph Workers"]
    ORCH --> AI["7 LangGraph AI Agents<br/>(Planning & Result/Report Synthesis)"]
    AI --> GW["AIGateway Router<br/>Capability Routing, Backoff, Circuit Breaker"]
    GW --> OR["OpenRouterAdapter"]
    GW --> GQ["GroqAdapter"]
    GW --> SV["SarvamAdapter"]
    ORCH -.->|execute_test_run_task Wiring Pending| MGR["ExecutionManager (app/execution/manager.py)<br/>Phase 1.1 Implemented"]
    MGR --> LOC["LocustExecutionEngine -> locust_worker.py<br/>Phases 1.2–2.3 Implemented"]
    MGR --> PW["PlaywrightExecutionEngine -> playwright_worker.py<br/>Phases 3.1–3.3 Implemented (3.4 Assertions/Evidence Pending)"]
```

### Key Documentation & Run Commands
- **Setup & Usage Guide:** [README.md](README.md)
- **Execution Engine Architecture:** [EXECUTION_ENGINE_ARCHITECTURE.md](EXECUTION_ENGINE_ARCHITECTURE.md)
- **Stage 7 API & Gateway Spec:** [TESTPILOT_AI_STAGE_7_API_AND_GATEWAY.md](TESTPILOT_AI_STAGE_7_API_AND_GATEWAY.md)
- **Database Schema Spec:** [TESTPILOT_AI_STAGE_5_POSTGRESQL_SCHEMA.md](TESTPILOT_AI_STAGE_5_POSTGRESQL_SCHEMA.md)
- **UML Specification:** [TESTPILOT_AI_STAGE_4_UML_DESIGN.md](TESTPILOT_AI_STAGE_4_UML_DESIGN.md)

```bash
alembic upgrade head

uvicorn app.main:app --reload --host 0.0.0.0 --port 8000


pytest -v
```
