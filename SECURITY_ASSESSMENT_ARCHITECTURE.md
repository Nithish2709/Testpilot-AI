# TestPilot AI — Security Assessment Architecture & Integration Analysis (Phase 5.1)

> **Status:** Design & Analysis Document Only — **no production code, database migrations, or live scans were executed in Phase 5.1.**

---

## 1. Existing Components Inspected

Every design decision below is grounded in verified existing modules:

| Component | Repository Path | Current Role | Reuse Decision |
| --- | --- | --- | --- |
| Execution Contracts | `app/execution/contracts.py` | `EngineType` (`locust`, `playwright`, `other`), `ExecutionStatus`, `StepStatus`, `EvidenceType`, `ExecutionRequest`, `EngineTaskSpec`, `EngineExecutionResult`, `EvidenceRef` | **Reuse** (add `SECURITY = "security"` or map under `other` in Phase 5.2) |
| Engine Coordinator | `app/execution/manager.py` | `ExecutionManager` registry, health check, config validation, sequential execution, `cancel()` | **Reuse directly** |
| Orchestration | `app/services/execution_orchestration_service.py` | Atomic `queued → running` DB transition, Redis execution locks, Phase 4.7 cancellation watcher, stale-result guard | **Reuse directly** |
| Reconciliation | `app/services/execution_reconciliation_service.py` | Detects stale locks, stale cancel signals, abandoned runs, JobStore mismatches | **Reuse directly** |
| Evidence Store & Service | `app/execution/evidence_store.py`, `app/services/evidence_service.py`, `app/models/Evidence.py` | Private run-isolated artifacts, path-traversal guards, secret redaction, `evidence` table (`http_trace`, `dom_snapshot`, `screenshot`, `log_excerpt`, `metrics_dump`, `other`) | **Reuse directly** (`Evidence` already supports `defect_id` & `result_id`!) |
| Core Execution Models | `app/models/TestRun.py`, `app/models/TestResult.py`, `app/models/Defect.py` | Immutable `configuration_snapshot`, status checks, `severity` (`low`/`medium`/`high`/`critical`), `status` (`open`/`triaged`/`resolved`/`closed`/`wontfix`) | **Reuse directly** for lifecycle & issue tracking |
| Reporting & Export | `app/models/Report.py`, `app/models/ReportExport.py`, `app/services/report_intelligence_service.py`, `app/services/report_export_service.py` | Durable JSONB `intelligence_snapshot`, PDF (`reportlab 5.1.3`) and XSS-safe HTML exports | **Extend** to include security findings section |
| Async Workers | `app/workers/celery_app.py`, `app/workers/dispatcher.py`, `app/workers/tasks.py` | Redis-backed Celery 5.7.0 (`include=["app.workers.tasks"]`), `JobStore`, atomic `claim_active_job` | **Reuse directly** |
| Locking & Cancel Signals | `app/core/cache.py` | Redis Lua ownership-aware locks, bounded-TTL `cancel:test_run:<id>` signals, reconnect cooldown | **Reuse directly** |
| Auth & SSRF Controls | `app/core/security.py`, `app/api/deps.py`, `app/core/middleware.py` | Argon2id + JWT RBAC, `validate_target_url(resolve_dns=True)`, `validate_redirect_url()`, `_is_disallowed_ip()`, structured `log_audit_event()` | **Reuse & strengthen** with explicit target authorization & egress control |

---

## 2. Security Assessment Scope & Check Catalogue

Only **authorized, non-destructive, rate-bounded** checks may run automatically. Checks requiring domain judgement or business context are explicitly marked for **human verification**.

| # | Category | Automated (Safe / Non-Destructive) | Requires Human Verification |
| --- | --- | --- | --- |
| 1 | **Authentication Weaknesses** | Unauthenticated access to protected endpoints; weak/missing token expiry; missing `401` on invalid/tampered JWT; username enumeration timing/message heuristics; insecure cookie flags (`HttpOnly`, `Secure`, `SameSite`) | Credential-stuffing resilience against real identity providers; MFA bypass workflows; account recovery social-engineering paths |
| 2 | **Authorization & Access Control** | Horizontal/vertical access matrix using two provisioned test accounts (BOLA/IDOR checks on authorized IDs); viewer attempting write endpoints; missing RBAC rejection | Complex multi-tenant business ownership rules; delegated permissions; approval-gate semantics |
| 3 | **SQL Injection (Safe Detection)** | Non-destructive error-based/syntax-indicator probes and benign boolean-differential checks using read-only parameters; DB error leakage detection (stack traces, SQL dialects) | Confirmed exploitability, blind time-based extraction, stored SQLi across multi-step batch jobs |
| 4 | **Cross-Site Scripting (XSS)** | Controlled benign canary reflection probes (unique non-executable token + harmless tag/attribute encoding check) in DOM/HTML responses; CSP header presence/strength | Complex DOM-XSS sinks across dynamic JS frameworks; stored XSS triggered by privileged admin workflows |
| 5 | **API Security Validation** | OpenAPI/schema mismatch; unexpected HTTP methods (`TRACE`/`OPTIONS`); mass-assignment field rejection using benign extra fields; excessive data exposure checks for known secret patterns; missing pagination limits | Semantic API abuse; undocumented partner/internal endpoints; GraphQL query-cost economics |
| 6 | **CSRF Protection Checks** | Presence & enforcement of CSRF tokens on state-changing browser forms; `SameSite` cookie attributes; `Origin`/`Referer` enforcement checks using non-destructive test endpoints | Cross-origin login CSRF chains; SSO/OAuth state-parameter flows across third-party IdPs |
| 7 | **Business-Logic Validation** | Negative/zero/boundary parameter validation on designated test records; missing idempotency-key behavior on non-destructive endpoints | Multi-step workflow abuse, pricing/discount manipulation, race-condition financial fraud |
| 8 | **Rate-Limiting Validation** | Bounded micro-burst test (strictly capped below configured ceiling) checking `429 Too Many Requests` and `Retry-After` headers on test endpoints | Distributed botnet evasion; CDN/WAF bypasses; production DDoS resilience |
| 9 | **Security Misconfiguration** | Missing/weak security headers (`CSP`, `HSTS`, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`); permissive CORS (`*` with credentials); exposed debug/admin endpoints; verbose server banners; TLS certificate validity | Cloud IAM policies, container escape surfaces, Kubernetes/network ACL posture |

---

## 3. Mandatory Authorization & Safety Architecture

Security checks **never** run merely because a URL exists in `applications`. They require an explicit, unexpired, scope-bound authorization gate:

1. **Explicit Target Authorization (`TargetAuthorization`)**
   - Admin/owner must explicitly record authorization for a target `application_id` before any security assessment can be queued.
   - Captures: `authorized_domains`, `allowed_path_prefixes`, `allowed_ports`, `environment` (`staging` / `dev` / `sandbox` — **`production` blocked by default** unless an explicit admin override policy is recorded), `valid_from`, `valid_until`, `max_rps`, `max_concurrency`, `approved_by_user_id`, and `authorization_evidence_note` (no secrets).
2. **Staging-First Execution Gate**
   - Assessments enforce `environment != "production"` by default.
3. **Strict Scope Enforcement & Redirect / SSRF Protection**
   - Every outbound request (including browser subresources and HTTP redirects) is checked against the authorized origin (`scheme`, `host`, `port`), `allowed_path_prefixes`, and `app/core/security.py::validate_target_url()` / `_is_disallowed_ip()`.
   - Out-of-scope redirects are **aborted before following** — never silently expanding scope.
   - **Known architectural limitation (inherited from Phase 3.5):** Application-layer URL checks alone cannot prevent DNS rebinding or browser-internal network egress to private IPs; production deployments **must** place security workers behind a restricted **network egress proxy / firewall policy** that blocks RFC 1918, loopback, link-local, and metadata IPs (`169.254.169.254`).
4. **Workload & Rate Limits**
   - Hard caps enforced before execution: `max_rps` (default `<= 5 req/s`), `max_total_requests`, `max_concurrency` (default `<= 2`), `max_duration_seconds`, and `allow_destructive_methods=False` (blocks `DELETE` and unapproved state-changing mutations unless explicitly enabled on synthetic staging records).
5. **No Sensitive Data Extraction & Secret Redaction**
   - Response bodies are scanned in memory for findings and **redacted via `sanitize_text_secrets()`** before creating evidence artifacts or finding records.
   - Passwords, JWTs, `Authorization` headers, `Set-Cookie` values, and API keys are never logged or stored raw.
6. **Full Audit Trail & Emergency Stop**
   - Every authorization grant/revocation, assessment start, scope violation, finding creation, and cancellation emits structured `log_audit_event()` records.
   - Emergency stop reuses Phase 4.7 cross-process cancellation (`cancel:test_run:<id>` + PostgreSQL `TestRun.status = 'cancelled'` + bounded subprocess termination).

---

## 4. Execution Flow Diagram

```mermaid
flowchart TD
    A["API Request (Admin/Developer)"] --> B{"TargetAuthorization Valid?\n(unexpired, domain/path/port, staging-first)"}
    B -- No --> X["Reject 403 / 422 + Audit Event"]
    B -- Yes --> C["Create Security Assessment & TestRun\n(immutable config + scope snapshot)"]
    C --> D["Dispatch via Celery (Redis broker)\n+ JobStore atomic claim"]
    D --> E["ExecutionOrchestrationService\n(atomic queued -> running + lock + cancel watcher)"]
    E --> F["Check Planner\n(declarative, non-destructive checks only)"]
    F --> G["Isolated Security Worker Subprocess\n(strict scope + rate cap + egress check)"]
    G --> H{"Cancel Signal or\nTimeout Observed?"}
    H -- Yes --> I["Graceful Stop -> Ownership-Safe Lock Release\n-> Preserve Partial Evidence"]
    H -- No --> J["Finding Validation & Deduplication\n(confidence + redaction)"]
    J --> K["Persist Evidence (EvidenceStore + PostgreSQL)\n& SecurityFindings / Defects"]
    K --> L["Deterministic Risk Scoring\n(CVSS-inspired severity summary)"]
    L --> M["Report Intelligence Snapshot & PDF/HTML Export\n(existing Phase 4.12 / 4.13 pipeline)"]
```

### Failure, Cancellation, Timeout & Retry Behaviour
- **Cancellation:** Uses existing `CacheBackend.request_cancellation()` + worker watcher thread; worker halts before the next check, terminates any child process cleanly, preserves already-persisted sanitized evidence, and leaves `TestRun.status = 'cancelled'`.
- **Timeouts:** Bounded per-check timeout and per-assessment `execution_timeout_seconds` using Phase 4.2.1 `EXECUTION_TIMEOUT` / `EXECUTION_TIMEOUT_CLEANUP_PENDING` semantics.
- **Retries:** Only transient pre-execution DB connectivity errors are retryable (Phase 4.3 rule). Started security assessments are **never** blindly retried to avoid duplicate probing of targets.
- **Worker Crash:** Handled by existing `ExecutionReconciliationService` (Phase 4.4); locks expire safely via TTL and stale ownership tokens cannot release newer locks.

---

## 5. Proposed Database Design (No Migrations Created in Phase 5.1)

Reuse `TestRun`, `TestResult`, `Defect`, `Evidence`, `Report`, and `ReportExport`. Introduce **only** the two genuinely missing domain tables (plus optional FK linkage on `defects`/`test_runs` only if needed):

```mermaid
erDiagram
    APPLICATIONS ||--o{ TARGET_AUTHORIZATIONS : "authorized by"
    USERS ||--o{ TARGET_AUTHORIZATIONS : "approves"
    PROJECTS ||--o{ TEST_RUNS : "executes"
    TARGET_AUTHORIZATIONS ||--o{ SECURITY_ASSESSMENTS : "permits"
    TEST_RUNS ||--|| SECURITY_ASSESSMENTS : "tracks lifecycle"
    SECURITY_ASSESSMENTS ||--o{ SECURITY_FINDINGS : "produces"
    TEST_RESULTS ||--o{ SECURITY_FINDINGS : "optional check ref"
    DEFECTS ||--o| SECURITY_FINDINGS : "optional promotion"
    EVIDENCE ||--o{ SECURITY_FINDINGS : "supports"
```

### Model-by-Model Evaluation

| Proposed Model | Recommendation | Purpose, Key Fields & Constraints |
| --- | --- | --- |
| **`TargetAuthorization`** | **ADD (New Table)** | Mandatory legal/safety gate before any scan. Fields: `authorization_id` (PK), `application_id` (FK `RESTRICT`), `approved_by` (FK `users`), `environment` (`staging`/`dev`/`sandbox`/`production`), `allowed_domains` (JSONB), `allowed_path_prefixes` (JSONB), `allowed_ports` (JSONB), `max_rps` (`INTEGER > 0`), `max_concurrency` (`INTEGER > 0`), `allow_destructive` (`BOOLEAN DEFAULT false`), `status` (`active`/`revoked`/`expired`), `valid_from`, `valid_until`, `created_at`. Index on `(application_id, status, valid_until)`. |
| **`SecurityAssessment`** | **ADD (Lightweight Extension Table)** | Links a standard `TestRun` to its `TargetAuthorization` and frozen security scope snapshot without bloating `test_runs`. Fields: `assessment_id` (PK), `test_run_id` (FK unique -> `test_runs`), `authorization_id` (FK `RESTRICT` -> `target_authorizations`), `enabled_categories` (JSONB), `risk_score` (nullable float), `scope_snapshot` (JSONB immutable), `created_at`. |
| **`SecurityTestConfiguration`** | **REUSE `TestConfiguration` / JSON config** | Existing `TestConfiguration` or validated Pydantic `SecurityAssessmentConfig` stored inside `SecurityAssessment.scope_snapshot` avoids creating an extra redundant table. (Only add a separate table if reusable saved security templates become a user requirement.) |
| **`SecurityFinding`** | **ADD (New Table)** | Structured vulnerability data that `Defect` cannot cleanly enforce: `finding_id` (PK), `assessment_id` (FK -> `security_assessments`), `test_run_id` (FK -> `test_runs`), `result_id` (nullable FK -> `test_results`), `defect_id` (nullable FK -> `defects`), `category`, `cwe_id` (nullable), `owasp_category` (nullable), `severity` (`info`/`low`/`medium`/`high`/`critical`), `confidence` (`tentative`/`firm`/`confirmed`), `requires_human_verification` (`BOOLEAN`), `affected_url`, `http_method`, `parameter_name` (nullable), `sanitized_evidence_summary`, `remediation_guidance`, `fingerprint` (unique per `(assessment_id, fingerprint)` for deduplication), `status` (`open`/`false_positive`/`triaged`/`resolved`). |
| **`SecurityEvidence`** | **REUSE `Evidence`** | Existing `evidence` table already supports `http_trace`, `dom_snapshot`, `screenshot`, `log_excerpt`, `file_size_bytes`, `captured_at`, `evidence_metadata` (JSONB), `result_id`, `defect_id`, and `uq_evidence_run_storage_path`. No duplicate evidence table is needed. |

---

## 6. Security Testing Technology Evaluation

| Tool / Library | Best Fit in TestPilot AI | Limitations | Resource Profile | Integration Risk |
| --- | --- | --- | --- | --- |
| **Python HTTP Client (`httpx` — already installed)** | Auth/RBAC matrices, API security checks, header/CORS/TLS checks, CSRF token checks, safe SQLi/XSS reflection probes, micro-burst rate-limit tests | No JS execution / DOM-sink rendering | Very low (tens of MB per worker; deterministic async/sync control) | **Lowest** — full control over SSRF, redirects, rate limits, secret redaction, and process isolation |
| **Existing Playwright Engine** | DOM-based XSS reflection checks, CSRF form/cookie verification (`SameSite`, `HttpOnly`), SPA auth flow checks, visual screenshot & sanitized DOM evidence | High RAM/CPU per context; slow for large endpoint sweeps | Moderate–High (~150–400 MB per Chromium context; verified 1–3 contexts) | **Low** — already process-isolated and evidence-integrated |
| **OWASP ZAP (External Daemon / Sidecar)** | Optional deep passive/active web scanning plugin in a later phase | Heavy JVM memory footprint (1–2+ GB RAM); noisy active scanner risks violating non-destructive defaults; harder to enforce strict per-step secret redaction | High (requires dedicated container/sidecar + egress proxy) | **Medium–High** — should be **optional/deferred** behind a separate adapter in Phase 5.6+, never a hard dependency |
| **Existing Locust Engine** | **Do not use for security payloads**; reuse its rate-control/concurrency lessons only (or reserve strictly for availability/performance testing) | Designed for throughput, not security assertions or per-response inspection | Low–Moderate (10–250 VUs verified) | **N/A** — keep Locust focused on load testing |

**Recommended MVP Stack (Phases 5.2–5.5):** Pure Python declarative check engine (`httpx` + existing Playwright engine) running in a **process-isolated worker subprocess**, reusing `ExecutionManager`, `EvidenceStore`, and Redis cancellation signals.

---

## 7. Integration Risks & Mitigations

| Risk | Mitigation |
| --- | --- |
| **Accidental scanning of unauthorized or production targets** | Mandatory `TargetAuthorization` DB record + unexpired check + staging-first gate + strict origin/path/port allowlist |
| **SSRF via redirects or DNS rebinding** | Abort out-of-scope redirects before following; document and require network-layer egress proxy in production |
| **Destructive side effects on target state** | Default read-only/non-destructive checks only; block `DELETE` and destructive payloads; enforce hard `max_rps` & request budgets |
| **Secrets leaking into findings or evidence** | Mandatory `sanitize_text_secrets()` + DOM/header redaction prior to persistence; never store raw cookies/JWTs/passwords |
| **False positives overwhelming triage** | Explicit `confidence` (`tentative`/`firm`/`confirmed`) and `requires_human_verification` flags; never auto-claim exploitability |
| **Orphaned worker subprocesses on cancel/timeout** | Reuse existing Phase 2.2/3.2/4.7 bounded graceful-stop + ownership-aware lock release |

---

## 8. Recommended Implementation Roadmap

- **Phase 5.1 (Current — Complete):** Architecture & integration analysis (`SECURITY_ASSESSMENT_ARCHITECTURE.md`). No code/DB changes.
- **Phase 5.2 — Authorization & Safety Core:** Add `TargetAuthorization` and `SecurityAssessment` models + migration, domain service, RBAC endpoints, and strict scope/port/path validator.
- **Phase 5.3 — Security Execution Engine Foundation:** Add `SecurityExecutionEngine` extending `ExecutionEngine` + declarative check contracts + process-isolated HTTP check worker (`httpx`) reusing `ExecutionManager` and rate/budget limits.
- **Phase 5.4 — Core Non-Destructive Checks:** Implement Misconfiguration/Header/CORS checks, Auth/RBAC matrix checks, API security checks, CSRF checks, and bounded rate-limit verification against an offline test target.
- **Phase 5.5 — Safe Injection Probes & Playwright DOM Checks:** Add benign non-destructive SQLi differential/error checks and controlled XSS canary reflection checks (HTTP + existing Playwright harness) with strict redaction.
- **Phase 5.6 — Findings, Risk Scoring & Report Integration:** Add `SecurityFinding` model + deduplication, deterministic risk summary, and extend `ReportIntelligenceOut` / PDF / HTML exports with a Security Findings section.
- **Phase 5.7 (Optional) — OWASP ZAP Adapter & Egress Proxy Hardening:** Evaluate optional containerized ZAP sidecar strictly behind `TargetAuthorization` and network egress controls.

---

## 9. Phase 5.1 Confirmation

- **Production code modified:** None.
- **Database models or migrations created/modified:** None.
- **Live security scans or external requests executed:** None.
- **Other projects' containers, databases, or Redis data touched:** None.

---

## 10. Phase 5.2 Implementation Status — Target Authorization & Safety Core

Implemented components:
- **Model & Migration:** `app/models/TargetAuthorization.py`, `alembic/versions/0008_target_authorizations.py` (exact domains, ports, path prefixes, `max_rps`, `max_concurrency`, `allow_destructive`, `environment`, validity window, revocation metadata).
- **Schemas:** `app/schemas/security_authorization.py` (rejects wildcards, invalid ports, path traversal).
- **Enforcement Service:** `app/services/target_authorization_service.py` (active/expiry/revocation checks, project match, domain/port/path/redirect allowlists, SSRF via `validate_target_url()`, per-authorization RPS limit, ownership-aware concurrency slots, fail-closed on Redis outage, secret-redacted audit trail).
- **API Router:** `app/api/v1/security_authorizations.py` (`POST/GET /projects/{project_id}/security-authorizations`, `GET /security-authorizations/{authorization_id}`, `POST /security-authorizations/{authorization_id}/revoke`).
- **Scope Boundary:** No `SecurityAssessment`, `SecurityFinding`, vulnerability checks, or OWASP ZAP integration implemented yet.

---

## 11. Phase 5.3 Implementation Status — SecurityAssessment Lifecycle & Integration

Implemented components:
- **Model & Migration:** `app/models/SecurityAssessment.py`, `alembic/versions/0009_security_assessments.py` (1:1 unique link to `test_runs`, `RESTRICT` FK to `target_authorizations`, frozen `config_snapshot` & `scope_snapshot`, `schema_version="1.0"`, timestamps, failure metadata).
- **Schemas:** `app/schemas/security_assessment.py` (`SecurityAssessmentCreate`, `SecurityAssessmentOut`, `SecurityAssessmentStatusOut`).
- **Lifecycle Service:** `app/services/security_assessment_service.py` (subset-of-authorization validation, atomic conditional SQL `queued -> running -> completed/failed/cancelled`, idempotent cancel publishing Phase 4.7 Redis cancellation signals).
- **Celery Integration:** `execute_security_assessment_task` (`testpilot.execute_security_assessment`) in `app/workers/tasks.py` (JSON-only args, atomic claim, authorization revalidation before execution, concurrency slot ownership, `JobStore` sync; lifecycle shell only — no vulnerability scanners yet).
- **API Router:** `app/api/v1/security_assessments.py` (`POST/GET /projects/{project_id}/security-assessments`, `GET /security-assessments/{assessment_id}`, `GET /security-assessments/{assessment_id}/status`, `POST /security-assessments/{assessment_id}/cancel`).
- **State Transition Diagram:** `queued -> running -> (completed | failed | cancelled)`, `queued -> (failed | cancelled)`. Terminal states (`completed`, `failed`, `cancelled`) are immutable.

---

## 12. Phase 5.4 Implementation Status — Security Check Framework & Execution Contracts

Implemented under `app/execution/security/` (no vulnerability checks, no `SecurityFinding` model, no DB migration, no external scans):

- **Contracts (`contracts.py`):** Pydantic v2 models for `SecurityCheckCategory`, `SecurityCheckStatus` (`passed`, `failed`, `inconclusive`, `error`, `skipped`, `requires_human_verification`), `SecurityCheckSeverity`, `SecurityCheckConfidence`, `SecurityCheckRiskLevel`, `SecurityCheckMode`, `SecurityCheckCapability`, `SecurityEvidenceReference` (safe relative refs + secret redaction), `SecurityCheckSpec`, `SecurityCheckContext` (least-privilege, no raw credentials/DB/HTTPX client), `SecurityCheckRequest`, `SecurityCheckResult`, and `SecurityCheckExecutionSummary`.
- **Normalization (`normalize_security_check_result`):** Enforces spec-authoritative `check_id`/`version`/`category`, secret redaction across text/error/metadata fields, clears `severity` for `passed`/`skipped`, preserves `requires_human_verification`, and downgrades `confirmed` confidence on `inconclusive` outcomes to `tentative`.
- **Abstract Interface (`base.py`):** Provider-independent `SecurityCheck` ABC exposing `spec`, `validate_config()`, `execute(context, http_client, cancel_event)`, `cancel()`, and `normalize_result()`.
- **Deterministic Registry (`registry.py`):** `SecurityCheckRegistry` supports explicit registration only (no auto-discovery / dynamic module loading), duplicate rejection, ID/category lookup, and sorted deterministic resolution.
- **Execution Manager (`manager.py`):** `SecurityExecutionManager` performs pre-flight authorization validation, capability/permission/`allow_destructive` gating, per-check config validation, bounded concurrency (`ThreadPoolExecutor`), per-check timeout polling, per-check and global request budgets, cross-check cancellation propagation, failure isolation, and deterministic result ordering.
- **Safety-Enforced HTTP Abstraction (`http_client.py`):** `SafeSecurityHttpClient` wraps an abstract `SecurityHttpTransport` (never exposing raw `httpx.Client` to checks). Every request and every redirect hop (`max_redirects=5`) passes through the injected `OutboundAuthValidator` (`TargetAuthorizationService.validate_outbound_request`), enforcing approved host/port/path/scheme, SSRF checks, RPS limits, destructive-method blocking, request/response size caps, bounded timeouts, cancellation, and sensitive header/body redaction.
  - *Known limitation:* Application-layer URL/DNS validation alone cannot prevent DNS rebinding or kernel-level egress bypasses; production workers still require a restricted network egress proxy/firewall.

### Execution Sequence Diagram

```mermaid
sequenceDiagram
    participant Caller as Caller / Celery Task
    participant Mgr as SecurityExecutionManager
    participant Reg as SecurityCheckRegistry
    participant Auth as OutboundAuthValidator
    participant Check as SecurityCheck
    participant Http as SafeSecurityHttpClient

    Caller->>Mgr: execute(SecurityCheckRequest, cancel_event)
    Mgr->>Auth: pre-flight validate(target_base_url)
    Mgr->>Reg: resolve(check_ids, categories)
    Reg-->>Mgr: deterministically ordered checks
    Mgr->>Check: validate_config(per_check_config)
    loop Bounded Concurrency Pool
        Mgr->>Check: execute(context, http_client, local_cancel)
        Check->>Http: get(url)
        Http->>Auth: validate(url, is_redirect=false/true)
        Auth-->>Http: allow / deny
        Http-->>Check: SafeHttpResponse (redacted, bounded)
        Check-->>Mgr: raw SecurityCheckResult
        Mgr->>Mgr: normalize_result (redact + invariants)
    end
    Mgr-->>Caller: SecurityCheckExecutionSummary (ordered results)
```
