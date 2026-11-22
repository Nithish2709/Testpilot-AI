# Stage 3 — Software Architecture Design

**Project:** TestPilot AI  
**Stage status:** Completed (logical software architecture)  
**Scope:** Modules, responsibilities, interfaces, dependencies, component architecture and architecture review.

---

## 3.1 Architecture overview

TestPilot AI uses a modular architecture with nine major logical software modules.

```mermaid
flowchart TB
    U[Developer / Project Owner] --> M1[ M1: Presentation ]
    M1 --> M2[M2: Application API & Management]
    M2 --> M3[M3: AI Intelligence]
    M2 --> M4[M4: Test Orchestration]
    M2 --> M9[M9: Data Management]

    M3 --> M4
    M4 --> M5[M5: API Simulation - Locust]
    M4 --> M6[M6: Browser Testing - Playwright]
    M5 --> M7[M7: Result Analysis]
    M6 --> M7
    M7 --> M8[M8: Reporting]
    M8 --> M9
    M4 <--> M9
```

This is a logical module view, not a deployment diagram. It does not prescribe separate servers or microservices.

## 3.2 Major modules and responsibilities

### M1 — Presentation Module

**Purpose:** Provide the user-facing interface.

Components:

- Authentication UI
- Project Dashboard
- Project Configuration
- Test Configuration
- Live Monitoring
- Results Dashboard
- Report Viewer

Responsibilities:

- Collect target URL and feature descriptions.
- Let users configure testing parameters.
- Display execution status.
- Display results, evidence and reports.

### M2 — Application API & Management Module

**Purpose:** Provide the application backend entry point and manage projects and jobs.

Components:

- API Gateway / Router
- Authentication Controller
- Project Controller
- Configuration Manager
- Request Validator
- Job Controller

Responsibilities:

- Handle frontend API requests.
- Authenticate and authorize users.
- Create and manage projects.
- Validate target URLs and configuration.
- Start, query and cancel testing jobs through orchestration interfaces.

### M3 — AI Intelligence Module

**Purpose:** Perform tasks that require reasoning, planning and language understanding.

**Architectural decision:** One AI Intelligence module contains seven independently designed agents. LangGraph coordinates them. They are not seven separate microservices.

Internal components:

- LangGraph Workflow Engine
- Agent Registry
- State Manager
- Prompt Manager
- LLM Provider
- Output Validator
- Error Handler
- Execution Logger

Agents:

| Agent | Responsibility |
|---|---|
| Requirement Analyzer | Understand features, roles and expected behaviour |
| Application Explorer | Explore accessible UI and application functionality |
| Persona Generator | Create realistic user personas |
| Workflow Generator | Create valid and alternative action sequences |
| Test Coordinator | Prepare and coordinate test plans/instructions |
| Result Analyzer | Analyze failures and possible root causes using evidence |
| Report Generator | Generate structured testing reports |

The Test Coordinator plans and coordinates; it does not replace the deterministic Locust or Playwright execution engines.

### M4 — Test Orchestration Module

**Purpose:** Manage the lifecycle and coordination of test executions.

Components:

- Job Scheduler
- Execution Manager
- Workload Planner
- Worker Manager
- Job State Tracker
- Cancellation Manager

Responsibilities:

- Schedule test runs.
- Create execution specifications.
- Distribute workload between testing engines.
- Track engine-specific and overall job status.
- Support cancellation and partial completion.
- Coordinate test-data preparation and cleanup.
- Enforce workload limits and execution isolation.

### M5 — API Simulation Module

**Purpose:** Perform API-level load and functional simulation using Locust.

Components:

- API Workflow Loader
- Virtual User Generator
- Request Executor
- Load Controller
- Metrics Collector
- Assertion Engine

Responsibilities:

- Load validated API workflow specifications.
- Simulate the configured virtual users.
- Send requests to the authorized target.
- Collect response times, throughput and error metrics.
- Execute API-level assertions.

### M6 — Browser Testing Module

**Purpose:** Validate selected user journeys through real browser interactions using Playwright.

Components:

- Browser Manager
- Session Manager
- UI Interaction Engine
- Screenshot Manager
- Browser Assertion Engine
- Browser Log Collector

Responsibilities:

- Launch and manage browser sessions.
- Execute UI workflows.
- Validate visible application behaviour.
- Capture screenshots, browser logs and evidence.

### M7 — Result Analysis Module

**Purpose:** Convert raw execution evidence into meaningful findings.

Components:

- Result Collector
- Functional Validator
- Performance Analyzer
- Concurrency Analyzer
- Failure Classifier
- Root Cause Analyzer

Responsibilities:

- Combine evidence from Locust and Playwright.
- Compare expected and actual behaviour.
- Analyze latency, throughput and error rates.
- Investigate concurrency anomalies and data inconsistencies.
- Classify failures.
- Produce evidence-linked root-cause hypotheses.

### M8 — Reporting Module

**Purpose:** Produce user-readable testing reports.

Components:

- Report Builder
- Chart Generator
- Evidence Manager
- Recommendation Generator
- Export Manager

Responsibilities:

- Summarize test execution.
- Present functional, performance and concurrency findings.
- Link findings to evidence.
- Provide recommendations.
- Export reports, initially HTML/PDF as planned for the MVP.

### M9 — Data Management Module

**Purpose:** Provide persistence and data-access capabilities.

Components:

- Database Access Layer
- Project Repository
- Persona Repository
- Workflow Repository
- Execution Repository
- Result Repository
- Report Repository
- Cache Manager

Responsibilities:

- Persist users, projects, configurations, personas and workflows.
- Store execution metadata and results.
- Store report metadata and references to evidence.
- Provide controlled repository interfaces.
- Use PostgreSQL for persistent data and Redis for cache/task coordination.

---

## 3.3 Module interfaces and communication

Three communication styles are proposed.

| Style | Proposed mechanism | Use |
|---|---|---|
| Synchronous | Python service interfaces / FastAPI | Short request-response operations |
| Agent orchestration | LangGraph shared state and transitions | Coordinating the seven agents |
| Asynchronous | Celery + Redis | Long-running jobs and background execution |

### Conceptual agent task contract

```python
class AgentTask:
    task_id: str
    project_id: str
    input_data: dict
    execution_context: dict
```

### Conceptual agent result contract

```python
class AgentResult:
    task_id: str
    status: str
    result: dict
    errors: list
    metadata: dict
```

Possible statuses:

- `pending`
- `running`
- `completed`
- `partial`
- `failed`
- `cancelled`

These examples communicate the contract shape only. Exact Pydantic models, schemas, validation and versioning are deferred to detailed module/API design.

### Replaceable execution-engine interface

```python
from abc import ABC, abstractmethod

class ExecutionEngine(ABC):
    @abstractmethod
    def execute(self, specification):
        pass

    @abstractmethod
    def get_status(self, job_id):
        pass

    @abstractmethod
    def get_results(self, job_id):
        pass
```

Locust and Playwright adapters should implement an equivalent contract. This prevents the orchestration module from depending on engine-specific implementation details.

---

## 3.4 Module dependencies

| Source module | Depends on | Reason |
|---|---|---|
| Presentation | Application API & Management | Sends user requests and displays responses |
| API & Management | Data Management | Reads and persists project/configuration data |
| API & Management | AI Intelligence | Requests analysis and planning |
| API & Management | Test Orchestration | Creates and manages test jobs |
| AI Intelligence | Project data and application metadata | Produces requirements, personas and workflows |
| Test Orchestration | AI outputs and execution configuration | Builds and schedules test runs |
| API Simulation | Execution specifications | Runs API-level tests |
| Browser Testing | Execution specifications | Runs selected browser workflows |
| Result Analysis | Engine results and evidence | Produces findings |
| Reporting | Analysis results and evidence | Builds reports |
| Data Management | PostgreSQL / Redis | Persists and coordinates data |

Data Management is a shared persistence capability. Modules should access it through clear repository/service interfaces rather than tightly coupling themselves to database internals.

### Dependency and parallelism rules

- Application Explorer and Persona Generator can run in parallel after their inputs are available.
- Workflow Generator waits for the required requirements, persona and application metadata.
- Test Coordinator prepares the execution plan.
- Locust and Playwright can run concurrently when data, accounts and workload boundaries are safe or deliberately coordinated.
- Result Analysis waits for the required engine outputs.
- Reporting follows analysis.
- Agents do not directly invoke one another; LangGraph manages transitions and state.
- Avoid circular module dependencies.

---

## 3.5 Component architecture

```mermaid
flowchart TB
    subgraph UI["M1 Presentation"]
        UI1[Dashboard]
        UI2[Project and Test Configuration]
        UI3[Live Monitoring and Reports]
    end

    subgraph API["M2 Application API & Management"]
        API1[API Router]
        API2[Authentication and Project Controllers]
        API3[Request Validator and Job Controller]
    end

    subgraph AI["M3 AI Intelligence"]
        AI1[LangGraph Workflow Engine]
        AI2[Agent Registry and State Manager]
        AI3[Seven Independent Agents]
        AI4[LLM Provider and Output Validator]
    end

    subgraph ORCH["M4 Test Orchestration"]
        O1[Job Scheduler]
        O2[Workload Planner]
        O3[Execution Manager and State Tracker]
    end

    subgraph ENG["Testing Engines"]
        L[ M5 Locust API Simulation ]
        P[ M6 Playwright Browser Testing ]
    end

    subgraph ANALYSIS["M7 Result Analysis"]
        R1[Result Collector]
        R2[Functional, Performance and Concurrency Analysis]
        R3[Failure and Root Cause Analysis]
    end

    subgraph REPORT["M8 Reporting"]
        RP1[Report Builder]
        RP2[Charts, Evidence and Export]
    end

    subgraph DATA["M9 Data Management"]
        D1[Repositories and Data Access]
        D2[(PostgreSQL)]
        D3[(Redis)]
    end

    UI --> API
    API --> AI
    API --> ORCH
    API --> DATA
    AI --> ORCH
    ORCH --> L
    ORCH --> P
    L --> R1
    P --> R1
    R1 --> R2 --> R3 --> REPORT
    REPORT --> DATA
    ORCH <--> DATA
```

### Component design principles

- **Single responsibility:** Each component has a clear job.
- **High cohesion:** Related responsibilities stay together.
- **Loose coupling:** Components communicate through defined contracts.
- **Replaceability:** Locust/Playwright adapters can be replaced behind engine interfaces.
- **Testability:** Components can be tested independently.
- **Evidence traceability:** Findings should link back to execution evidence.

---

## 3.6 Architecture review and finalization

### Requirement coverage

| Requirement | Responsible module(s) |
|---|---|
| Project submission | M1, M2 |
| Requirement analysis | M3 |
| Application exploration | M3 |
| Persona and workflow generation | M3 |
| Concurrent execution planning | M4 |
| API virtual-user simulation | M5 |
| Browser workflow validation | M6 |
| Functional/performance/concurrency analysis | M7 |
| Reports | M8 |
| Persistence | M9 |

### Explicitly assigned supporting responsibilities

| Responsibility | Location |
|---|---|
| Target URL validation and authorization checks | M2 |
| SSRF protection | M2 and later system/network controls |
| Test data preparation and cleanup | M4, using defined data interfaces |
| Credential protection and secret redaction | M2/M9 and logging controls |
| Evidence capture | M5/M6; aggregation in M7 |
| Engine-level failure isolation | M4, M5 and M6 |
| Workload/rate limits | M4 |
| Job/resource monitoring | M4 and observability components |

### Scalability decision

The initial target is 10–500 virtual users, subject to benchmarking.

- Locust handles most API-level virtual users.
- Playwright handles a smaller number of real browser sessions.
- 500 virtual users does not mean 500 browsers.
- Local hardware should not be assumed to handle the complete workload.
- Remote/distributed load generation is a future System Design concern.

### Failure isolation decision

A failure in one engine should not automatically terminate the other engine.

The design should retain:

- Independent engine status
- Separate logs and error records
- Engine-specific cancellation
- Partial results when possible
- A final report that identifies incomplete testing

### Security review

The platform must only test applications with explicit authorization. Design controls include:

- Target URL validation
- SSRF protection
- Credential encryption
- Secret redaction
- Test environment and execution isolation
- Protection against unintended destructive actions
- Workload and rate limits

### Final architecture decisions

1. Nine logical software modules.
2. One AI Intelligence module containing seven independent agents.
3. LangGraph manages agent transitions and shared state.
4. FastAPI handles client-facing API requests.
5. Celery and Redis support background work.
6. Locust and Playwright are separate replaceable engines.
7. Result Analysis combines evidence from both engines.
8. PostgreSQL stores persistent project and execution data.
9. Deployment topology is not decided in this stage.

**Stage 3 status: COMPLETED.**

---

## 3.7 What this stage does not finalize

The following remain open for later stages:

- Exact database schema and relationships
- Detailed agent contracts and internal prompts
- Application Explorer discovery implementation
- API workflow generation and validation
- Persona-to-Locust mapping
- Browser/API synchronization details
- Race-condition proof methodology
- Test account/data provisioning and cleanup implementation
- Final report structure and scoring
- Deployment topology and distributed worker architecture

Do not treat these as implemented or finalized.

## Next stage

**Stage 4 — UML Design**

1. Class Diagram
2. Sequence Diagrams
3. Activity Diagrams
4. Component Diagram
