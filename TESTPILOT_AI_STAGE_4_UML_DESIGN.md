# TestPilot AI — Stage 4: Comprehensive UML Design Specification

**Document Version:** 2.0 (Reconciled Baseline — November 2026)  
**Status:** Approved Architectural Model  
**Scope:** Formal Object-Oriented and Dynamic Models for TestPilot AI, incorporating all 12 Reconciled Architecture Decisions.

---

## 1. Executive Summary & Design Principles

TestPilot AI is an autonomous, multi-agent application testing and reliability platform designed to stress-test authorized web applications through concurrent functional journeys, load simulation (10–500 virtual users via Locust), and browser-level validation (via Playwright).

### Reconciled Architecture Alignment
This UML specification formalizes the reconciled decisions reached between Stage 3 (Logical Architecture), Stage 4 (UML Design), Stage 5 (Database Design), and Stage 6 (Module-Level Design):
1. **TargetApplication Independence:** A `TargetApplication` exists independently of a project. A `Project` targets exactly one `TargetApplication`. A single `TargetApplication` can be referenced across multiple `Projects` (e.g., functional testing project vs. soak testing project).
2. **Configuration vs. Snapshots:** Reusable `TestConfigurationTemplate` entities define testing profiles, but every `TestRun` owns an immutable `TestRunConfiguration` snapshot ensuring historical reproducibility.
3. **Requirement ↔ Workflow Traceability:** Many-to-many relationship mediated via `RequirementWorkflow`.
4. **Defect ↔ TestResult Correlation:** Many-to-many relationship mediated via `DefectTestResult`. `Evidence` artifacts (screenshots, traces, logs) strictly originate from a `TestResult` and support one or more `Defects`.
5. **Strict Workflow Versioning:** Workflow definitions are versioned across `Workflow`, `WorkflowVersion`, and `WorkflowExecution`. Every execution references the exact immutable version executed.
6. **AI Reasoning vs. Deterministic Execution Separation:**
   - AI agents (LangGraph) propose plans, explore, and hypothesize.
   - Deterministic modules (Test Orchestration, Testing Engine, Result Processing, Reporting Module) manage execution lifecycle, assertions, metric normalization, and rendering.
7. **Exploration Separation & Approval Gate:** UI Exploration and API Discovery are decoupled capabilities. Generated workflows must pass a human or policy-based Review and Approval Gate prior to execution.

---

## 2. Reconciled Domain Class Diagram

The following class diagram specifies the entity models, their attributes, visibility, relationships, and multiplicity.

```mermaid
classDiagram
    class User {
        +UUID user_id
        +String username
        +String email
        +String password_hash
        +String role
        +Boolean is_active
        +DateTime created_at
        +DateTime updated_at
        +register()
        +authenticate()
    }

    class TargetApplication {
        +UUID application_id
        +UUID owner_id
        +String name
        +String base_url
        +String environment
        +String auth_type
        +JSON auth_credentials_ref
        +DateTime created_at
        +DateTime updated_at
        +validate_url_and_ssrf()
        +check_authorization()
    }

    class Project {
        +UUID project_id
        +UUID user_id
        +UUID application_id
        +String project_name
        +String description
        +DateTime created_at
        +DateTime updated_at
        +create_project()
        +archive_project()
    }

    class Requirement {
        +UUID requirement_id
        +UUID project_id
        +String req_code
        +String title
        +String description
        +String category
        +String priority
        +JSON acceptance_criteria
        +DateTime created_at
    }

    class Workflow {
        +UUID workflow_id
        +UUID project_id
        +String workflow_name
        +String description
        +Boolean is_active
        +DateTime created_at
    }

    class WorkflowVersion {
        +UUID version_id
        +UUID workflow_id
        +Integer version_number
        +JSON steps
        +String changelog
        +String status
        +DateTime created_at
        +publish()
        +deprecate()
    }

    class RequirementWorkflow {
        +UUID requirement_id
        +UUID workflow_id
        +DateTime linked_at
    }

    class Persona {
        +UUID persona_id
        +UUID project_id
        +String persona_name
        +String user_role
        +String behaviour_description
        +Float concurrency_weight
        +Integer min_think_time_ms
        +Integer max_think_time_ms
        +Integer typing_speed_wpm
    }

    class PersonaWorkflow {
        +UUID persona_id
        +UUID workflow_id
        +Float execution_probability
    }

    class TestConfigurationTemplate {
        +UUID template_id
        +UUID project_id
        +String name
        +Integer virtual_users
        +Integer duration_seconds
        +Integer ramp_up_seconds
        +String load_profile
        +Float failure_rate_threshold
        +Integer max_latency_threshold_ms
    }

    class TestRun {
        +UUID test_run_id
        +UUID project_id
        +UUID template_id
        +String status
        +DateTime started_at
        +DateTime completed_at
        +JSON configuration_snapshot
        +start()
        +cancel()
    }

    class WorkflowExecution {
        +UUID execution_id
        +UUID test_run_id
        +UUID version_id
        +UUID persona_id
        +Integer virtual_user_index
        +String engine_type
        +String status
        +DateTime started_at
        +DateTime completed_at
        +JSON execution_log
    }

    class TestResult {
        +UUID result_id
        +UUID execution_id
        +UUID test_run_id
        +String step_identifier
        +Integer sequence_order
        +Integer latency_ms
        +Integer http_status_code
        +Boolean is_successful
        +String error_message
        +DateTime executed_at
    }

    class Defect {
        +UUID defect_id
        +UUID test_run_id
        +String defect_type
        +String severity
        +String description
        +String root_cause_hypothesis
        +DateTime detected_at
    }

    class DefectTestResult {
        +UUID defect_id
        +UUID result_id
        +DateTime linked_at
    }

    class Evidence {
        +UUID evidence_id
        +UUID test_run_id
        +UUID result_id
        +UUID defect_id
        +String evidence_type
        +String storage_path
        +JSON metadata
        +DateTime created_at
    }

    class PerformanceMetric {
        +UUID metric_id
        +UUID test_run_id
        +DateTime timestamp
        +Integer active_users
        +Float requests_per_second
        +Float avg_latency_ms
        +Float p95_latency_ms
        +Float p99_latency_ms
        +Float error_rate
        +Float cpu_utilization
        +Float memory_utilization
    }

    class Report {
        +UUID report_id
        +UUID test_run_id
        +String title
        +String summary
        +JSON execution_summary
        +JSON ai_insights
        +String pdf_storage_path
        +DateTime generated_at
    }

    class AgentExecution {
        +UUID execution_id
        +UUID project_id
        +UUID test_run_id
        +String agent_name
        +String state_name
        +JSON prompt_context
        +JSON agent_output
        +Integer prompt_tokens
        +Integer completion_tokens
        +DateTime executed_at
    }

    User "1" --> "0..*" TargetApplication : registers
    User "1" --> "0..*" Project : owns
    TargetApplication "1" <-- "0..*" Project : targets
    Project "1" *-- "0..*" Requirement : defines
    Project "1" *-- "0..*" Workflow : contains
    Workflow "1" *-- "1..*" WorkflowVersion : versions
    Requirement "1..*" -- "0..*" Workflow : traces via RequirementWorkflow
    Project "1" *-- "0..*" Persona : defines
    Persona "0..*" -- "0..*" Workflow : assigned via PersonaWorkflow
    Project "1" *-- "0..*" TestConfigurationTemplate : manages
    TestConfigurationTemplate "0..1" <-- "0..*" TestRun : derived from
    Project "1" *-- "0..*" TestRun : executes
    TestRun "1" *-- "0..*" WorkflowExecution : orchestrates
    WorkflowVersion "1" <-- "0..*" WorkflowExecution : instantiates
    Persona "1" <-- "0..*" WorkflowExecution : executed by
    WorkflowExecution "1" *-- "0..*" TestResult : produces
    TestRun "1" *-- "0..*" Defect : detects
    Defect "0..*" -- "1..*" TestResult : correlates via DefectTestResult
    TestResult "1" *-- "0..*" Evidence : captures
    Defect "0..1" <-- "0..*" Evidence : supported by
    TestRun "1" *-- "0..*" PerformanceMetric : records
    TestRun "1" *-- "0..*" Report : generates
    Project "1" *-- "0..*" AgentExecution : logs
```

---

## 3. System Component Architecture Diagram

The component diagram details the interaction between the **Nine Stage 3 Logical Modules** and the **Five Stage 6 Core Engines**, strictly enforcing boundary separation between AI reasoning, deterministic orchestration, and test execution.

```mermaid
graph TB
    subgraph M1_Presentation["M1: Presentation Module"]
        UI_Dash["Dashboard & Config UI"]
        UI_Mon["Live Telemetry Stream"]
        UI_Rep["Report & Evidence Viewer"]
    end

    subgraph M2_API["M2: Application API & Management Module"]
        API_GW["FastAPI Core Gateway"]
        Auth_Mgr["Security & Authorization Service"]
        Proj_Mgr["Project & Application Controller"]
        Approval_Gate["Workflow Review & Approval Gate"]
    end

    subgraph M3_AI["M3: AI Intelligence Module (LangGraph)"]
        RA["Requirement Analyzer Agent"]
        AE["Application Explorer Agent"]
        PG["Persona Generator Agent"]
        WG["Workflow Generator Agent"]
        TC["Test Coordinator Agent (Planning Only)"]
        RA_AI["Result Analyzer Agent (Hypothesis Only)"]
        RG["Report Generator Agent (Narrative Only)"]
    end

    subgraph M4_Orch["M4: Test Orchestration Module"]
        Scheduler["Deterministic Task Scheduler"]
        Dispatch["Celery Worker Dispatcher"]
        Lifecycle["Run Lifecycle & Cancellation Manager"]
    end

    subgraph Engines["Execution Layer (Stage 6 Simulation & Testing Engines)"]
        SimEng["Simulation Engine (Locust)<br/>- 10 to 500 Virtual Users<br/>- API Invariant Validation"]
        TestEng["Browser Testing Engine (Playwright)<br/>- Real Browser Journeys<br/>- DOM & Screenshot Capture"]
    end

    subgraph M7_Result["M7: Result Processing Module"]
        Norm["Metric Normalizer & Invariant Checker"]
        DefectDetector["Concurrency & Defect Classifier"]
        Corr["Trace & Evidence Correlator"]
    end

    subgraph M8_Report["M8: Reporting Module"]
        ChartGen["Telemetry Chart Generator"]
        DocRender["PDF / HTML Report Exporter"]
    end

    subgraph M9_Data["M9: Data Management Module"]
        PG_DB[("PostgreSQL 16+<br/>17+ Normalized Tables")]
        Redis_Store[("Redis Broker & Live Cache")]
        Prometheus["Prometheus Metric Exporter"]
    end

    %% Flows
    M1_Presentation -->|HTTP / REST / WS| M2_API
    M2_API -->|Directs State| M3_AI
    M2_API -->|Triggers Execution| M4_Orch
    M3_AI -->|Submit Candidate Workflows| Approval_Gate
    Approval_Gate -->|Approved Workflows| M9_Data
    M3_AI -.->|Prepared Plan| M4_Orch

    M4_Orch -->|Dispatches Workers| SimEng
    M4_Orch -->|Dispatches Browsers| TestEng

    SimEng -->|Raw Metrics & Status| M7_Result
    TestEng -->|Step Traces & Screenshots| M7_Result
    M7_Result -->|Structured Failures| RA_AI
    RA_AI -.->|Grounded Hypotheses| M8_Report
    M7_Result -->|Verified Findings| M8_Report
    M8_Report -->|Narratives & Charts| M9_Data

    M4_Orch <-->|Tasks & State| Redis_Store
    M2_API <-->|Entities| PG_DB
    M7_Result -->|Results & Evidence| PG_DB
    SimEng -.->|RPS / Latency| Prometheus
```

---

## 4. Sequence Diagrams

### 4.1 End-to-End Autonomous Testing Lifecycle

```mermaid
sequenceDiagram
    autonumber
    actor User as Developer / QA Engineer
    participant API as FastAPI Management API
    participant AI as LangGraph AI Module
    participant Gate as Review & Approval Gate
    participant Orch as Test Orchestration (Celery)
    participant Sim as Simulation Engine (Locust)
    participant Browser as Testing Engine (Playwright)
    participant Result as Result Processing Module
    participant DB as PostgreSQL Database

    User->>API: 1. Register TargetApplication & Create Project
    API->>DB: Store TargetApplication & Project
    User->>API: 2. Input Requirements / Target URL
    API->>AI: Trigger Requirement & Exploration Graph
    AI->>AI: Requirement Analyzer extracts rules
    AI->>AI: Application Explorer inspects sitemap / OpenAPI
    AI->>AI: Persona & Workflow Generator build workflows
    AI->>Gate: Submit candidate workflows for verification
    User->>Gate: Inspect & Approve Workflows
    Gate->>DB: Save Workflow & WorkflowVersion (Active)

    User->>API: 3. Start Test Run (Select Template or Custom VU=100)
    API->>DB: Create TestRun & freeze configuration_snapshot
    API->>Orch: Dispatch TestRun
    Orch->>AI: Request execution plan (Test Coordinator)
    AI-->>Orch: Return planned persona-to-workflow allocations
    Orch->>DB: Create WorkflowExecution rows

    par Concurrent Execution (Deterministic)
        Orch->>Sim: Launch 90 Virtual Users (Locust)
        Sim->>Sim: Execute HTTP requests with think times
        Sim-->>Result: Stream latency, status codes, invariant fails
    and Browser Journey Execution
        Orch->>Browser: Launch 10 Virtual Users (Playwright)
        Browser->>Browser: Execute UI flows, fill forms, submit
        Browser-->>Result: Emit DOM dumps, screenshots, step results
    end

    Result->>Result: Invariant validation & concurrency classification
    Result->>DB: Insert TestResults, Defect records, Evidence
    Result->>AI: Pass anomalies to Result Analyzer AI
    AI-->>Result: Return evidence-grounded root-cause hypothesis
    Result->>DB: Update Defects with hypotheses

    Orch->>API: Test Run Finished
    API->>DB: Finalize TestRun status='COMPLETED'
    API->>User: Notify run completed & render report
```

### 4.2 Application Exploration vs. API Discovery Separation

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant API as Management API
    participant Security as Authorization & SSRF Validator
    participant Explorer as Application Explorer Agent
    participant Target as Target Application System
    participant Gate as Human/Policy Approval Gate
    participant DB as PostgreSQL

    Dev->>API: Initiate Discovery (Target URL + Auth Token)
    API->>Security: Validate Target Host, DNS, SSRF rules
    alt SSRF / Unauthorized Host
        Security-->>API: Reject Request (403 Forbidden)
        API-->>Dev: Execution Aborted: Target not authorized
    else Authorized
        Security-->>API: Target Verified
    end

    par UI Crawling
        API->>Explorer: Explore UI Journeys
        Explorer->>Target: GET / (Render DOM, locate forms & buttons)
        Target-->>Explorer: HTML / SPA Content
        Explorer->>Explorer: Identify User Flows (Login, Checkout, Profile)
    and Authorized API Discovery
        API->>Explorer: Discover API endpoints
        Explorer->>Target: Inspect /openapi.json, Swagger, or API docs
        Target-->>Explorer: API Schema / Specification
        Explorer->>Explorer: Map Endpoints, Payloads & Invariants
    end

    Explorer->>Gate: Emit Generated Candidate Workflows
    Note over Gate: Workflows CANNOT be executed automatically
    Dev->>Gate: Review generated steps & assert parameters
    Gate->>DB: Commit Workflow & WorkflowVersion
    Gate-->>Dev: Workflow Version 1 Activated
```

### 4.3 Result Processing & Root-Cause Correlation

```mermaid
sequenceDiagram
    autonumber
    participant Engine as Locust / Playwright
    participant Processor as Result Processing Module
    participant Invariant as Invariant Checker
    participant DB as PostgreSQL
    participant AI as Result Analyzer AI

    Engine->>Processor: Stream raw HTTP response (Status 200, latency 420ms)
    Processor->>Invariant: Check business invariants
    Note over Invariant: Rule: Vacancies must never exceed 0.<br/>Response body: "Seat allocated: 12A" while prior response also allocated 12A.
    Invariant-->>Processor: Invariant VIOLATION: Double-allocation detected!
    Processor->>DB: Save TestResult (is_successful=False, error="Seat 12A double allocated")
    Processor->>DB: Save Evidence (payload snapshot, response body, headers)
    Processor->>DB: Create Defect (type="RACE_CONDITION", severity="CRITICAL")
    Processor->>DB: Link DefectTestResult(defect_id, result_id)

    Processor->>AI: Analyze Defect Context (Payloads, logs, timestamps)
    AI->>AI: Correlate concurrent thread timestamps (Δt = 4ms)
    AI-->>Processor: Explanation: "Concurrent transactions lacked row-level lock (SELECT FOR UPDATE) on Seat 12A."
    Processor->>DB: Update Defect root_cause_hypothesis
```

---

## 5. Activity Diagrams

### High-Concurrency Execution & Invariant Verification Activity

```mermaid
stateDiagram-v2
    [*] --> InitializeRun
    InitializeRun --> FreezeSnapshot: Snapshot TestConfiguration & WorkflowVersions
    FreezeSnapshot --> ProvisionWorkers: Allocate Locust & Playwright Workers

    state ExecutionLoop {
        [*] --> SpawnVUs: Ramp up 10 to 500 Virtual Users
        SpawnVUs --> ExecuteStep: Step action (API or Browser)
        ExecuteStep --> ApplyThinkTime: Simulate realistic human pacing
        ApplyThinkTime --> CollectResponse: Record HTTP status & timing
        CollectResponse --> CheckInvariants: Validate Business Assertions
        
        state CheckInvariants {
            [*] --> FunctionalCheck
            FunctionalCheck --> ConcurrencyCheck: Cross-thread state check
            ConcurrencyCheck --> [*]
        }
        
        CheckInvariants --> RecordResult: Log TestResult & Evidence
        RecordResult --> NextStepOrRepeat
        NextStepOrRepeat --> [*]: Workflow execution done
    }

    ExecutionLoop --> AggregateMetrics: Run completed or cancelled
    AggregateMetrics --> DetectAnomalies: Filter latency spikes & invariant violations
    DetectAnomalies --> AIAnalysis: Result Analyzer AI hypotheses
    AIAnalysis --> CompileReport: Generate executive summary & charts
    CompileReport --> [*]
```

---

## 6. UML Verification Matrix

| UML Element | Architecture Decision Enforced | Verification Status |
|---|---|---|
| **`TargetApplication` (1) ↔ `Project` (N)** | Decision 1: A Project targets exactly one application; an application can serve multiple projects. | Verified in Class & Component diagrams. |
| **`TestConfigurationTemplate` vs. `TestRun.configuration_snapshot`** | Decision 2: Reusable template separated from immutable historical run snapshot. | Verified in Class & Sequence diagrams. |
| **`RequirementWorkflow`** | Decision 3: M:N relationship between Requirements and Workflows. | Verified in Class diagram. |
| **`DefectTestResult`** | Decision 4: M:N relationship between Defects and TestResults; Evidence belongs to Result. | Verified in Class & Sequence diagrams. |
| **`Workflow` → `WorkflowVersion` → `WorkflowExecution`** | Decision 5: Three-tier versioning model ensuring execution reproducibility. | Verified in Class & State diagrams. |
| **Nine Logical Modules** | Decision 6: All Stage 3 modules preserved; Stage 6 engines mapped as core components. | Verified in Component diagram. |
| **AI vs. Deterministic Split** | Decisions 7, 8, 9: AI reasons/plans/explains; core engines orchestrate/normalize/render. | Verified in Component & Sequence diagrams. |
| **UI Exploration vs. API Discovery** | Decision 12: Independent exploration pipelines with strict security and approval gate. | Verified in Sequence diagram 4.2. |

---

**End of Stage 4 UML Design Specification.**
