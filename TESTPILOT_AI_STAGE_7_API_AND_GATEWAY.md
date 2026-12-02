# TestPilot AI — Stage 7: API Design, Integration & Multi-Provider AI Gateway

**Version:** 1.0.0  
**Status:** Implemented & Verified  
**Prefix:** `/api/v1`

---

## 1. API Design & Architectural Alignment

The Stage 7 FastAPI backend exposes RESTful, resource-oriented APIs built on top of the reconciled PostgreSQL domain models (Stage 5), nine Stage 3 logical modules, and five Stage 6 execution/analysis modules.

### Core Architectural Guarantees
- **1 Project -> Exactly 1 TargetApplication:** Application registration (`POST /api/v1/applications`) and project creation (`POST /api/v1/projects`) are strictly separate operations. A single `TargetApplication` may be targeted by multiple `Projects`.
- **Immutable Snapshots & Versioning:** Every `TestRun` freezes its execution parameters inside `configuration_snapshot`, and `Workflows` maintain versioned step definitions via `WorkflowVersion` with a human/policy review gate (`approve` / `reject`).
- **Non-Blocking Long-Running Operations:** AI requirement analysis, test execution orchestration, and report generation enqueue work to Celery/Redis and return **HTTP 202 Accepted** immediately with a trackable `job_id` (`GET /api/v1/jobs/{job_id}`).
- **AI vs. Deterministic Separation:** All seven AI agents call the centralized `AIGateway`. Neither agents nor HTTP handlers talk directly to concrete AI SDKs.

---

## 2. Standard Request & Response Contracts

### Success Envelope
```json
{
  "success": true,
  "message": "Project created successfully",
  "data": {
    "project_id": "uuid",
    "application_id": "uuid",
    "project_name": "TestPilot AI",
    "status": "active"
  }
}
```

### Paginated Collection Data
Collection endpoints accept `page` (default `1`), `page_size` (`1–100`, default `20`), `sort_by`, `sort_order` (`asc`/`desc`), and resource filters (`status`, `search`, `priority`, `test_type`, `application_type`).

### Error Envelope
All domain errors, validation failures, rate limits, and database constraint errors return:
```json
{
  "success": false,
  "error": {
    "code": "PROJECT_NOT_FOUND",
    "message": "The requested project does not exist.",
    "details": {}
  },
  "request_id": "correlation-uuid"
}
```

### Idempotency Protection
Creation and async dispatch endpoints (`POST /applications`, `POST /projects`, `POST /projects/{id}/requirements/analyze`, `POST /test-runs`, `POST /test-runs/{id}/reports`) honor the `Idempotency-Key` request header via the shared Redis-backed `IdempotencyStore` to prevent duplicate creation on client retries.

---

## 3. API Endpoint Reference (`/api/v1`)

| Group | Method | Path | Status | Auth / Role |
|---|---|---|---|---|
| **Auth** | `POST` | `/api/v1/auth/register` | `201` | Public |
| | `POST` | `/api/v1/auth/login` | `200` | Public |
| | `POST` | `/api/v1/auth/refresh` | `200` | Refresh Token |
| | `POST` | `/api/v1/auth/logout` | `200` | Authenticated |
| | `GET` | `/api/v1/auth/me` | `200` | Authenticated |
| | `PATCH` | `/api/v1/auth/users/{user_id}/role` | `200` | `admin` |
| **Applications** | `GET` | `/api/v1/applications` | `200` | Owner / `admin` |
| | `POST` | `/api/v1/applications` | `201` | `developer`, `admin` |
| | `GET` | `/api/v1/applications/{application_id}` | `200` | Owner / `admin` |
| **Projects** | `GET` | `/api/v1/projects` | `200` | Owner / `admin` |
| | `POST` | `/api/v1/projects` | `201` | `developer`, `admin` |
| | `GET` | `/api/v1/projects/{project_id}` | `200` | Owner / `admin` |
| | `PATCH` | `/api/v1/projects/{project_id}` | `200` | Owner (`developer`, `admin`) |
| | `DELETE` | `/api/v1/projects/{project_id}` | `204` | Owner (`developer`, `admin`) |
| **Requirements** | `POST` | `/api/v1/projects/{project_id}/requirements/analyze` | `202` | Owner (`developer`, `admin`) |
| | `GET` | `/api/v1/projects/{project_id}/requirements` | `200` | Owner / `admin` |
| **Personas** | `POST` | `/api/v1/projects/{project_id}/personas` | `201` | Owner (`developer`, `admin`) |
| | `GET` | `/api/v1/projects/{project_id}/personas` | `200` | Owner / `admin` |
| **Workflows** | `POST` | `/api/v1/projects/{project_id}/workflows` | `201` | Owner (`developer`, `admin`) |
| | `GET` | `/api/v1/projects/{project_id}/workflows` | `200` | Owner / `admin` |
| | `GET` | `/api/v1/workflows/{workflow_id}` | `200` | Owner / `admin` |
| | `POST` | `/api/v1/workflows/{workflow_id}/approve` | `200` | Owner (`developer`, `admin`) |
| | `POST` | `/api/v1/workflows/{workflow_id}/reject` | `200` | Owner (`developer`, `admin`) |
| **Test Configs** | `POST` | `/api/v1/projects/{project_id}/test-configurations` | `201` | Owner (`developer`, `admin`) |
| | `GET` | `/api/v1/projects/{project_id}/test-configurations` | `200` | Owner / `admin` |
| **Test Runs** | `POST` | `/api/v1/test-runs` | `202` | Owner (`developer`, `admin`) |
| | `GET` | `/api/v1/test-runs` | `200` | Owner / `admin` |
| | `GET` | `/api/v1/test-runs/{test_run_id}` | `200` | Owner / `admin` |
| | `POST` | `/api/v1/test-runs/{test_run_id}/cancel` | `200` | Owner (`developer`, `admin`) |
| | `GET` | `/api/v1/test-runs/{test_run_id}/results` | `200` | Owner / `admin` |
| **Reports** | `POST` | `/api/v1/test-runs/{test_run_id}/reports` | `202` | Owner (`developer`, `admin`) |
| | `GET` | `/api/v1/test-runs/{test_run_id}/reports` | `200` | Owner / `admin` |
| | `GET` | `/api/v1/reports/{report_id}` | `200` | Owner / `admin` |
| **Jobs & Health** | `GET` | `/api/v1/jobs/{job_id}` | `200` | Authenticated |
| | `GET` | `/api/v1/health` | `200` | Public |
| | `GET` | `/api/v1/admin/ai/health` | `200` | `admin` |

---

## 4. Authentication, Authorization & API Security

- **Password Hashing:** `Argon2id` via `argon2-cffi` (`app/core/security.py`).
- **Tokens:** Short-lived JWT Access Tokens (`15m`) + rotating Refresh Tokens (`7d`) validated with `PyJWT`. Logout adds JTIs to the Redis revocation list (`revoked_token:{jti}`).
- **RBAC & Ownership:** Roles `admin`, `developer`, and `viewer`. `viewer` is strictly read-only (`403 FORBIDDEN` on mutations). Every project/application/test-run endpoint checks resource ownership in the service layer.
- **SSRF Defense (`validate_target_url`):**
  - Allows only `http://` and `https://`.
  - Rejects `localhost`, `.local`, `.internal`, embedded credentials, IPv4 private/loopback/link-local/multicast/reserved ranges (`10.0.0.0/8`, `127.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`), and IPv6 loopback/ULA/link-local (`::1`, `fc00::/7`, `fe80::/10`).
  - Performs DNS resolution verification to guard against DNS rebinding attacks.
- **Request Limits & Rate Limiting:** Middleware rejects bodies exceeding `MAX_REQUEST_SIZE_BYTES` with `413 Payload Too Large`, binds `X-Request-ID` & `X-Correlation-ID` to structured logs with automatic secret redaction, and enforces Redis-backed rate limits returning `429 Too Many Requests` + `Retry-After`.
- **OpenAPI / Swagger:** Available at `/openapi.json`, `/docs`, and `/redoc`.

---

## 5. Multi-Provider AI Gateway Architecture

```mermaid
flowchart TD
    Agents["Seven LangGraph Agents<br/>(Requirement, Explorer, Persona, Workflow, Coordinator, Result, Report)"] --> Gateway["AIGateway Interface<br/>(generate / generate_structured / stream)"]
    Gateway --> Router["Capability & Policy Router<br/>- Order: AI_PROVIDER_ORDER<br/>- Capability Filter<br/>- Retry + Backoff + Jitter<br/>- Circuit Breaker"]
    Router --> OR["OpenRouterAdapter<br/>(Bearer + HTTP-Referer + X-Title)"]
    Router --> GQ["GroqAdapter<br/>(Bearer + Groq Field Sanitizer)"]
    Router --> SV["SarvamAdapter<br/>(api-subscription-key + JSON Fallback)"]
    Router --> Future["FutureProviderAdapter<br/>(via BaseProviderAdapter)"]
```

### Provider Configuration Variables
Configure provider routing purely via environment variables (see `.env.example`):
- `AI_PRIMARY_PROVIDER=openrouter`
- `AI_PROVIDER_ORDER=openrouter,groq,sarvam`
- `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `SARVAM_API_KEY`
- `OPENROUTER_MODEL`, `GROQ_MODEL`, `SARVAM_MODEL`
- `AI_MAX_RETRIES`, `AI_PROVIDER_TIMEOUT`, `AI_TOTAL_REQUEST_TIMEOUT`, `AI_FALLBACK_ENABLED`
- `AI_CIRCUIT_BREAKER_THRESHOLD`, `AI_CIRCUIT_BREAKER_COOLDOWN_SECONDS`

### Fallback, Retry & Error Policy
- **Triggers retry + fallback:** HTTP `429` (rate limit), quota exhaustion (immediate failover without futile same-provider retry), HTTP `5xx`, timeouts, and connection errors. Respects `Retry-After` headers and applies exponential backoff + jitter bounded by total timeout.
- **Does NOT silently fall back:** Invalid API keys (`401/403`), invalid model IDs (`404`), malformed request schemas (`400/422`), and content policy refusals raise immediately so configuration mistakes are never masked.
- **Circuit Breaker:** Opens after `AI_CIRCUIT_BREAKER_THRESHOLD` consecutive transient failures; transitions to `half_open` after cooldown and resets to `closed` on recovery.

### Adding a New AI Provider
1. Implement `BaseProviderAdapter` (`app/ai/gateway/base.py`) or subclass `HTTPChatAdapter` (`app/ai/gateway/adapters/http_base.py`).
2. Declare each model's `ModelConfig` (`supports_structured_output`, `supports_tool_calling`, `supports_streaming`, `maximum_output_tokens`, `free_tier`).
3. Register the adapter via `gateway.register_adapter("provider_name", adapter)` and add `"provider_name"` to `AI_PROVIDER_ORDER`. No agent code needs changes.

---

## 6. Running Automated Tests

```bash
# Run all database, API, security, AI gateway, and LangGraph tests
pytest -v
```
