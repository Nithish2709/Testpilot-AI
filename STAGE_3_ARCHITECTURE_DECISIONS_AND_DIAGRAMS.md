# TestPilot AI — Stage 3 Architecture Decisions and Diagrams

This document is a concise decision record for the Stage 3 software architecture.

## Architecture decision record

### ADR-001 — Modular logical architecture

**Decision:** Organize the platform into nine major logical modules.

**Reason:** Keep responsibilities clear and modules independently testable without introducing premature microservice complexity.

**Consequence:** Module boundaries and interfaces should remain explicit. Deployment boundaries will be decided during System Design.

### ADR-002 — One AI Intelligence module with seven agents

**Decision:** Keep seven independently designed agents inside one AI Intelligence module.

**Reason:** LangGraph can coordinate the agents through shared state and explicit transitions without requiring seven separately deployed services.

**Consequence:** Agents should have structured inputs/outputs. LangGraph owns agent flow; agents should not directly call each other.

### ADR-003 — Hybrid testing engines

**Decision:** Use Locust for most API-level virtual users and Playwright for selected real-browser workflows.

**Reason:** API simulation is more resource-efficient for large virtual-user counts, while browser automation validates actual UI journeys.

**Consequence:** The initial 10–500 virtual-user target must be benchmarked. It does not imply 500 browser instances.

### ADR-004 — Replaceable execution engines

**Decision:** Place Locust and Playwright behind a common conceptual execution-engine interface.

**Reason:** The orchestration module should not depend on engine-specific internals.

**Consequence:** Each engine exposes execution, status and result retrieval through a stable contract.

### ADR-005 — Asynchronous long-running execution

**Decision:** Use Celery and Redis for background job execution and coordination.

**Reason:** Long-running test jobs should not block frontend API requests.

**Consequence:** Job state transitions, retries, cancellation and partial results need explicit design in later module/API work.

### ADR-006 — Evidence-based result analysis

**Decision:** AI may suggest root causes, but must not state an unverified explanation as a confirmed defect.

**Reason:** Findings need to be trustworthy and traceable.

**Consequence:** Store and reference relevant requests, responses, logs, screenshots, metrics and timestamps.

### ADR-007 — Security and authorization

**Decision:** Only run tests against targets for which the user has authorization.

**Required controls:** Target URL validation, SSRF protection, credential encryption, secret redaction, execution isolation, destructive-action protection and workload limits.

## Module inventory

| ID | Module | Key components |
|---|---|---|
| M1 | Presentation | Authentication UI, dashboard, project/test configuration, live monitoring, results/report viewer |
| M2 | Application API & Management | Router, authentication/project controllers, configuration manager, request validator, job controller |
| M3 | AI Intelligence | LangGraph, agent registry, state manager, prompt manager, LLM provider, output validator, seven agents |
| M4 | Test Orchestration | Scheduler, execution manager, workload planner, worker manager, job tracker, cancellation manager |
| M5 | API Simulation | Workflow loader, virtual-user generator, request executor, load controller, metrics collector, assertion engine |
| M6 | Browser Testing | Browser/session manager, UI interaction engine, screenshot manager, browser assertions, browser logs |
| M7 | Result Analysis | Result collector, functional validator, performance analyzer, concurrency analyzer, failure/root-cause analysis |
| M8 | Reporting | Report builder, chart generator, evidence manager, recommendation generator, export manager |
| M9 | Data Management | Data access, repositories, cache manager, PostgreSQL and Redis integration |

## High-level dependency diagram

```mermaid
flowchart LR
    M1[Presentation] --> M2[API and Management]
    M2 --> M3[AI Intelligence]
    M2 --> M4[Test Orchestration]
    M2 --> M9[Data Management]
    M3 --> M4
    M4 --> M5[Locust]
    M4 --> M6[Playwright]
    M5 --> M7[Result Analysis]
    M6 --> M7
    M7 --> M8[Reporting]
    M8 --> M9
```

## End-to-end workflow

```mermaid
flowchart TD
    A[Submit target URL and feature descriptions] --> B[Validate request and authorization]
    B --> C[Analyze requirements]
    C --> D[Explore application]
    C --> E[Generate personas]
    D --> F[Generate workflows]
    E --> F
    F --> G[Prepare test plan]
    G --> H[Schedule execution]
    H --> I[Locust API simulation]
    H --> J[Playwright browser tests]
    I --> K[Collect evidence]
    J --> K
    K --> L[Analyze functional, performance and concurrency results]
    L --> M[Generate report]
```

## Important boundaries

- This is **software architecture**, not deployment architecture.
- A logical module is not automatically a separate microservice.
- LangGraph orchestrates agents; it does not replace Locust or Playwright.
- Test Coordinator prepares and coordinates execution; testing engines perform the actual interactions.
- PostgreSQL is for persistent records; Redis is for temporary cache/task coordination.
- Target-application infrastructure monitoring requires authorized instrumentation or access.
- Distributed workers and remote load generation remain future System Design topics.

## Open decisions for later stages

- Database schema
- Exact agent contracts
- Application exploration method
- API workflow validation
- Persona-to-virtual-user mapping
- Browser/API synchronization
- Race-condition proof
- Test data lifecycle
- Report scoring
- Deployment and distributed execution
