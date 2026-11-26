# TestPilot AI --- Module-Level Design and Architecture

## 1. Project Overview

**TestPilot AI** is an autonomous multi-agent application testing and
reliability platform. It accepts an application URL, application
requirements, user roles, expected behaviours, and test configuration.
It then plans and executes realistic application workflows, simulates
concurrent users, validates application behaviour, analyses the results,
and generates a report.

The platform is designed to identify:

-   Functional failures
-   Performance and response-time issues
-   Concurrency problems and race conditions
-   Data inconsistencies
-   Workflow failures

### Example scenario

Consider a freelancing marketplace with three user roles:

-   **Client:** creates projects and hires freelancers.
-   **Freelancer:** views projects and submits applications.
-   **Administrator:** manages users and platform activity.

TestPilot AI can simulate multiple clients trying to hire the same
freelancer for a position that has only one vacancy. It checks whether
the application correctly allows only one successful hire.

------------------------------------------------------------------------

## 2. High-Level Architecture

The architecture is divided into five major modules:

1.  AI Agent Module
2.  Simulation Engine
3.  Testing Engine
4.  Result Processing Module
5.  Reporting Module

The AI Agent Module plans and coordinates the testing process. The
Simulation Engine manages virtual users and workload scheduling. The
Testing Engine executes workflows and validates expected behaviour. The
Result Processing Module analyses execution evidence. Finally, the
Reporting Module presents the findings.

### Architecture diagram

``` mermaid
flowchart TD
    U["Developer / Project Owner"] --> FE["React Frontend"]
    FE --> API["FastAPI Backend"]
    API --> DB[("PostgreSQL")]
    API --> ORCH["AI Agent Orchestrator<br/>LangGraph"]

    subgraph AI["1. AI Agent Module"]
        RA["Requirement Analyzer"]
        AE["Application Explorer"]
        PG["Persona Generator"]
        WG["Workflow Generator"]
        TC["Test Coordinator"]
        RAN["Result Analyzer"]
        RG["Report Generator"]

        RA --> AE --> PG --> WG --> TC
        RAN --> RG
    end

    ORCH --> RA
    TC --> SIM["2. Simulation Engine"]

    subgraph SIMMOD["Simulation Engine Components"]
        UA["User Allocator"]
        WS["Workload Scheduler"]
        SM["Session Manager"]
        EC["Execution Controller"]
    end

    SIM --> UA --> WS --> SM --> EC

    EC --> TE["3. Testing Engine"]

    subgraph TEST["Testing Engine Components"]
        API_RUN["API Test Runner"]
        BROWSER["Browser Test Runner"]
        ASSERT["Assertion Engine"]
        PERF["Performance Collector"]
        CONC["Concurrency Validator"]
        EVID["Evidence Collector"]
    end

    TE --> API_RUN
    TE --> BROWSER
    API_RUN --> ASSERT
    BROWSER --> ASSERT
    ASSERT --> PERF
    ASSERT --> CONC
    PERF --> EVID
    CONC --> EVID

    EVID --> RP["4. Result Processing Module"]

    subgraph RESULT["Result Processing Components"]
        ING["Result Ingestion"]
        NORM["Normalizer"]
        MET["Metrics Calculator"]
        CLASS["Failure Classifier"]
        CORR["Correlation / Root Cause Analysis"]
        SEV["Severity and Prioritization"]
    end

    RP --> ING --> NORM --> MET --> CLASS --> CORR --> SEV

    SEV --> RAN
    RG --> REPORT["5. Report Output<br/>HTML / PDF"]
    REPORT --> FE

    SIM -. "Locust: API-level load" .-> TARGET["Target Application"]
    TE -. "Playwright: selected UI workflows" .-> TARGET
    TARGET --> EVID
    DB --- API
    REDIS[("Redis / Queue")] <--> API
    CELERY["Celery Background Workers"] <--> REDIS
    CELERY --> ORCH
```

### Simplified execution flow

``` mermaid
flowchart TD
    A["Submit application URL and requirements"] --> B["Analyse requirements"]
    B --> C["Explore application"]
    C --> D["Generate user personas"]
    D --> E["Generate test workflows"]
    E --> F["Prepare execution plan"]
    F --> G["Allocate and schedule virtual users"]
    G --> H["Execute API and browser tests"]
    H --> I["Validate expected behaviour"]
    I --> J["Collect metrics and evidence"]
    J --> K["Process results and classify failures"]
    K --> L["Generate HTML / PDF report"]
```

> The diagrams show the logical architecture. They do not imply that
> every agent runs simultaneously or that every workflow must follow one
> fixed path. The orchestrator can request clarification, retry a
> planning step, or preserve partial results when a stage fails.

------------------------------------------------------------------------

## 3. Module 1 --- AI Agent Module

### Purpose

The AI Agent Module understands the application requirements, explores
the application, creates realistic user personas, generates workflows,
and coordinates the testing process.

It uses AI for reasoning and planning. Actual HTTP requests, browser
actions, metric calculations, and database operations should be
performed by deterministic services.

### Main agents

  -----------------------------------------------------------------------
  Agent                               Responsibility
  ----------------------------------- -----------------------------------
  Requirement Analyzer                Understands the application
                                      description, roles, business rules,
                                      and expected behaviour

  Application Explorer                Inspects the target application and
                                      identifies pages, forms, routes,
                                      and available interactions

  Persona Generator                   Creates realistic user types and
                                      their goals

  Workflow Generator                  Converts personas and requirements
                                      into executable test workflows

  Test Coordinator                    Creates and coordinates the
                                      execution plan

  Result Analyzer                     Interprets processed test results
                                      and suggests evidence-based
                                      explanations

  Report Generator                    Organises findings into a
                                      human-readable report
  -----------------------------------------------------------------------

### Shared workflow state

The agents need a shared state so that each stage can access the
information produced by previous stages.

``` python
from typing import TypedDict

class TestPilotState(TypedDict):
    project_id: str
    application_url: str
    requirements: dict
    application_structure: dict
    personas: list[dict]
    workflows: list[dict]
    test_configuration: dict
    execution_plan: dict
    execution_results: dict
    failure_analysis: dict
    final_report: dict
```

### Example workflow

For a freelancing marketplace:

1.  Requirement Analyzer identifies the client, freelancer, and
    administrator roles.
2.  Application Explorer inspects the available pages and interactions.
3.  Persona Generator creates client and freelancer personas.
4.  Workflow Generator creates actions such as create project, apply for
    project, and hire freelancer.
5.  Test Coordinator prepares the execution plan and passes it to the
    Simulation Engine.

### Important design principle

-   Use AI agents for understanding, planning, and interpreting.
-   Use Python services for deterministic execution, calculations,
    validation, and persistence.
-   Do not treat an AI-generated explanation as a proven root cause
    unless supporting evidence exists.

------------------------------------------------------------------------

## 4. Module 2 --- Simulation Engine

### Purpose

The Simulation Engine creates and manages virtual users. It decides how
many users should participate, which persona each user represents, and
when each user should begin executing a workflow.

### Main responsibilities

-   Allocate virtual users to personas.
-   Schedule workload execution.
-   Control ramp-up and execution duration.
-   Manage user sessions and test data.
-   Start and monitor load-generation workers.
-   Collect execution-level metrics.

### Internal components

  -----------------------------------------------------------------------
  Component                           Responsibility
  ----------------------------------- -----------------------------------
  User Allocator                      Distributes the total virtual-user
                                      count across personas

  Workload Scheduler                  Controls when users start and how
                                      workload increases

  Session Manager                     Manages user sessions and
                                      authentication context

  Execution Controller                Starts, coordinates, and stops test
                                      execution

  Load Generator                      Uses Locust for large-scale
                                      API-level virtual users

  Browser Controller                  Uses Playwright for selected
                                      real-browser workflows

  Metrics Collector                   Collects workload and execution
                                      metrics
  -----------------------------------------------------------------------

### User allocation formula

\[ U_i = U `\times `{=tex}P_i \]

Where:

-   (U_i) = number of users assigned to persona (i)
-   \(U\) = total number of virtual users
-   (P_i) = proportion assigned to persona (i), expressed as a decimal

The proportions should add up to 1:

\[ `\sum`{=tex}\_{i=1}\^{n} P_i = 1 \]

### Example

Suppose the test uses 100 virtual users:

  Persona           Percentage   Assigned users
  --------------- ------------ ----------------
  Client                   40%               40
  Freelancer               50%               50
  Administrator            10%               10
  **Total**           **100%**          **100**

### Simple Python allocation example

``` python
total_users = 100

personas = {
    "client": 0.40,
    "freelancer": 0.50,
    "admin": 0.10
}

allocation = {
    role: int(total_users * percentage)
    for role, percentage in personas.items()
}

print(allocation)
```

This example calculates user allocation only. It does not create or run
concurrent users.

### Hybrid execution strategy

-   **Locust:** suitable for generating a large number of API-level
    virtual users.
-   **Playwright:** suitable for a smaller, selected number of
    real-browser workflows.

A target of 500 virtual users does not mean launching 500 browser
instances. Most load can be generated at the API layer, while browser
sessions validate important user journeys.

### Useful workload metrics

**Throughput**

\[ `\text{Throughput}`{=tex} =
`\frac{\text{Total requests}}{\text{Total time}}`{=tex} \]

**Error rate**

\[ `\text{Error Rate}`{=tex} =
`\frac{\text{Failed requests}}{\text{Total requests}}`{=tex}
`\times 100`{=tex} \]

**Average response time**

\[ `\text{Average Response Time}`{=tex} =
`\frac{\sum_{i=1}^{n} t_i}{n}`{=tex} \]

Where (t_i) is the response time of request (i), and (n) is the total
number of requests.

**P95 latency:** the response-time value at or below which 95% of the
measured requests completed.

------------------------------------------------------------------------

## 5. Module 3 --- Testing Engine

### Purpose

The Testing Engine executes the generated workflows against the target
application and checks whether the actual behaviour matches the expected
behaviour.

### Difference from the Simulation Engine

-   **Simulation Engine:** manages users, workload, scheduling, and
    sessions.
-   **Testing Engine:** performs actions and validates the application's
    behaviour.

### Main testing responsibilities

#### 5.1 Functional testing

Checks whether a feature behaves as expected.

Example:

-   Expected: a client creates a project.
-   Actual: the API returns a successful response and a unique project
    ID.
-   Validation: the project ID exists and belongs to the correct client.

An HTTP 200 response alone does not prove that the business operation
succeeded.

#### 5.2 API testing

Checks application endpoints by sending HTTP requests and validating:

-   HTTP status codes
-   Response body and required fields
-   Business rules
-   Response time
-   Error behaviour
-   Resulting application state, where verification is available

Locust can generate API traffic at scale.

#### 5.3 Browser testing

Uses Playwright to perform selected user-interface workflows:

-   Open a browser.
-   Navigate to a page.
-   Fill forms.
-   Click buttons.
-   Verify visible content.
-   Capture screenshots and browser errors.

Basic Playwright example:

``` python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()

    page.goto("https://example.com")

    print(page.title())

    browser.close()
```

#### 5.4 Performance testing

Measures how the application behaves under workload.

Important measurements include:

-   Response time
-   Throughput
-   Error rate
-   P95 latency

Example:

If 1,000 requests are sent in 20 seconds:

\[ `\text{Throughput}`{=tex} = `\frac{1000}{20}`{=tex} = 50 \]

The throughput is 50 requests per second.

If 50 requests fail:

\[ `\text{Error Rate}`{=tex} = `\frac{50}{1000}`{=tex}
`\times 100`{=tex} = 5% \]

#### 5.5 Concurrency testing

Checks whether simultaneous actions cause incorrect application state.

Example: two clients attempt to hire the same freelancer for one
available position.

Expected result:

-   Only one hiring operation succeeds.
-   The other operation is rejected safely.
-   The final application state contains one valid hire.

A race condition occurs when the result depends on the timing or
ordering of concurrent operations.

### Internal components

  -----------------------------------------------------------------------
  Component                           Responsibility
  ----------------------------------- -----------------------------------
  Test Executor                       Controls test-case execution

  API Test Runner                     Executes API workflows

  Browser Test Runner                 Executes selected UI workflows
                                      using Playwright

  Assertion Engine                    Compares actual results with
                                      expected results

  Performance Collector               Captures timing and throughput
                                      measurements

  Concurrency Validator               Checks outcomes of simultaneous
                                      operations

  Evidence Collector                  Stores logs, screenshots,
                                      responses, and related evidence
  -----------------------------------------------------------------------

### Example assertion

An API might return HTTP 200 but fail to persist the project in the
database. If the test's expected behaviour includes successful
persistence, the assertion should fail. This is a test failure even
though the HTTP request itself returned a success status.

------------------------------------------------------------------------

## 6. Module 4 --- Result Processing Module

### Purpose

The Result Processing Module receives raw execution data from the
Testing Engine. It organises the data, calculates metrics, classifies
failures, correlates evidence, and prepares structured findings.

### Processing pipeline

1.  **Result ingestion:** receive API results, browser results, metrics,
    logs, screenshots, and assertion outcomes.
2.  **Normalization:** convert results from different runners into a
    common structure.
3.  **Validation:** check whether required result fields and evidence
    are available.
4.  **Metric calculation:** calculate error rate, average response time,
    throughput, and percentiles.
5.  **Failure classification:** categorise functional, performance,
    concurrency, and execution/infrastructure failures.
6.  **Correlation:** connect related failures, requests, users,
    workflows, and timestamps.
7.  **Root-cause analysis:** produce possible explanations supported by
    available evidence.
8.  **Severity and prioritisation:** estimate impact and urgency.
9.  **Persistence:** store structured results for reporting and later
    comparison.

### Important distinction

The Testing Engine detects a failed assertion. The Result Processing
Module analyses and organises that failure.

For example:

-   Testing Engine: detects that a project was not persisted.
-   Result Processing: classifies it as a functional failure, groups
    related evidence, and determines its severity.
-   Result Analyzer agent: may suggest a possible explanation based on
    the evidence.

### Common failure categories

  -----------------------------------------------------------------------
  Category                            Example
  ----------------------------------- -----------------------------------
  Functional                          Project creation does not save the
                                      project

  Performance                         P95 latency exceeds the configured
                                      threshold

  Concurrency                         Two clients successfully hire one
                                      single-position freelancer

  Execution / infrastructure          Browser fails to launch or a test
                                      worker disconnects
  -----------------------------------------------------------------------

### Metric formulas

\[ `\text{Error Rate}`{=tex} =
`\frac{\text{Failed requests}}{\text{Total requests}}`{=tex}
`\times 100`{=tex} \]

\[ `\text{Average Response Time}`{=tex} =
`\frac{\sum_{i=1}^{n} t_i}{n}`{=tex} \]

\[ `\text{Throughput}`{=tex} =
`\frac{\text{Total requests}}{\text{Total time}}`{=tex} \]

P95 is a percentile, not an average. It represents the latency threshold
at or below which 95% of observations fall.

### Internal components

-   Result Ingestion
-   Result Normalizer
-   Metrics Calculator
-   Failure Classifier
-   Correlation and Root-Cause Analyzer
-   Severity and Prioritization
-   Result Repository

### Evidence-based analysis

The system should distinguish between:

-   **Observed fact:** what the test actually measured or captured.
-   **Possible cause:** an explanation inferred from the evidence.
-   **Unverified hypothesis:** a cause that needs further investigation.

The platform must not present an AI-generated hypothesis as a confirmed
root cause.

------------------------------------------------------------------------

## 7. Module 5 --- Reporting Module

### Purpose

The Reporting Module converts processed test findings into a clear
report that developers and project owners can understand and act on.

### Report contents

1.  Executive summary
2.  Application and test configuration
3.  Test scope and execution environment
4.  Personas and workflows executed
5.  Total users and workload configuration
6.  Performance metrics
7.  Functional failures
8.  Concurrency findings
9.  Evidence such as logs and screenshots
10. Possible causes and confidence/limitations
11. Recommendations and next steps

### Internal components

  Component                Responsibility
  ------------------------ ------------------------------------------
  Report Data Aggregator   Collects structured findings and metrics
  Template Renderer        Places data into report templates
  Chart Generator          Creates performance and failure charts
  Evidence Embedder        Adds relevant screenshots and logs
  Export Service           Produces HTML and PDF reports
  Report Storage           Stores generated reports and metadata

### Possible implementation technologies

-   Python for report-generation logic
-   Jinja2 for HTML templates
-   Matplotlib for charts
-   WeasyPrint or a similar renderer for PDF export
-   PostgreSQL for report metadata
-   File or object storage for PDFs and screenshots

These are proposed implementation choices, not completed integrations.

### Difference from Result Processing

-   **Result Processing:** interprets execution data and prepares
    structured findings.
-   **Reporting:** presents those findings in a readable format.

------------------------------------------------------------------------

## 8. How the Five Modules Work Together

Consider the concurrent hiring scenario:

1.  The AI Agent Module understands the rule that only one client can
    hire the freelancer for the available position.
2.  It generates client personas and a workflow that attempts to hire
    the same freelancer.
3.  The Simulation Engine allocates users and schedules the concurrent
    workload.
4.  The Testing Engine executes the hiring requests and validates the
    final application state.
5.  The Result Processing Module checks the responses and available
    state evidence, classifies any duplicate-hire issue, and calculates
    relevant metrics.
6.  The Reporting Module creates a report with the finding, evidence,
    severity, and recommendations.

------------------------------------------------------------------------

## 9. Supporting Platform Technologies

The following is the proposed supporting stack:

  -----------------------------------------------------------------------
  Layer                   Proposed technology     Purpose
  ----------------------- ----------------------- -----------------------
  Frontend                React                   Project configuration
                                                  and result dashboard

  Backend API             Python, FastAPI         Receives requests and
                                                  exposes platform APIs

  AI orchestration        LangGraph               Coordinates agent
                                                  workflows and shared
                                                  state

  Browser automation      Playwright              Executes selected
                                                  real-browser workflows

  Load testing            Locust                  Generates API-level
                                                  virtual-user workloads

  Database                PostgreSQL              Stores projects,
                                                  configurations, and
                                                  structured results

  Background jobs         Celery                  Runs longer tasks
                                                  outside
                                                  request-response cycles

  Queue / cache           Redis                   Supports task brokering
                                                  and caching

  Monitoring              Prometheus and Grafana  Monitors platform and
                                                  test execution metrics
  -----------------------------------------------------------------------

### Proposed API endpoints

  Method   Endpoint                    Purpose
  -------- --------------------------- ------------------------------
  POST     `/projects`                 Create a project
  POST     `/projects/{id}/analyze`    Start requirement analysis
  POST     `/projects/{id}/personas`   Generate or request personas
  POST     `/tests`                    Create and start a test run
  GET      `/tests/{id}/status`        Retrieve test status
  GET      `/tests/{id}/results`       Retrieve processed results

These are proposed endpoints for the design, not a claim that they have
already been implemented.

------------------------------------------------------------------------

## 10. Key Architecture and Engineering Considerations

### AI versus deterministic services

Do not turn every operation into an AI agent.

  Use AI for                      Use deterministic code for
  ------------------------------- ----------------------------
  Understanding requirements      Sending HTTP requests
  Planning personas               Executing browser actions
  Generating workflows            Calculating metrics
  Interpreting failure evidence   Validating assertions
  Explaining findings             Saving records and files

### Scalability

A target of 500 virtual users is a design goal, not a guaranteed
capacity. Actual capacity depends on the resources available to the
TestPilot platform, the target application, workload type, and execution
configuration.

Use API-level load generation for most virtual users and reserve browser
automation for selected workflows.

### Security and isolation

-   Validate target URLs and prevent server-side request forgery (SSRF).
-   Test only applications for which the project owner has permission.
-   Encrypt stored credentials and redact secrets from logs.
-   Isolate projects and test runs.
-   Use safe test data and controlled test environments.
-   Prevent accidental destructive actions.
-   Apply workload limits and execution timeouts.

### Observability

Monitor both:

1.  **TestPilot AI itself:** API health, worker health, queue depth,
    resource usage, and execution failures.
2.  **The target application:** response times, errors, and application
    state where authorised instrumentation is available.

Do not assume that TestPilot can see internal target-application metrics
without suitable access or instrumentation.

------------------------------------------------------------------------

## 11. MVP Scope

The initial version should focus on a manageable end-to-end testing
workflow.

### MVP features

-   Project submission
-   AI-based requirement analysis
-   Application exploration
-   Persona and workflow generation
-   Configurable virtual-user count
-   Locust-based API load testing
-   Selected Playwright browser workflows
-   Functional assertions
-   Basic performance metrics
-   Failure classification and evidence collection
-   Basic failure analysis
-   HTML/PDF report generation

### Future enhancements

-   Advanced race-condition detection
-   Distributed load generation
-   Advanced security testing
-   Adaptive AI-generated workloads
-   Automatic test-environment provisioning
-   Historical test comparisons
-   GitHub integration
-   Deeper application observability

------------------------------------------------------------------------

## 12. Module Responsibility Summary

  -----------------------------------------------------------------------
  Module                  Main question it        Main output
                          answers                 
  ----------------------- ----------------------- -----------------------
  AI Agent Module         What should be tested,  Personas, workflows,
                          and how?                execution plan

  Simulation Engine       How many users run, and Scheduled workload and
                          when?                   managed users

  Testing Engine          Does the application    Test outcomes and raw
                          behave correctly?       evidence

  Result Processing       What do the results     Metrics, classified
  Module                  mean?                   failures, analysis

  Reporting Module        How should the findings HTML/PDF report
                          be communicated?        
  -----------------------------------------------------------------------

------------------------------------------------------------------------

## 13. Design Completion Checklist

-   [x] Identified the five major modules.
-   [x] Defined the responsibilities of each module.
-   [x] Identified the seven AI agents.
-   [x] Defined the hybrid Locust and Playwright execution approach.
-   [x] Defined the main testing responsibilities.
-   [x] Defined the result-processing pipeline.
-   [x] Defined the report contents and generation components.
-   [x] Documented the proposed supporting technologies and APIs.
-   [ ] Finalised database schema and entity relationships.
-   [ ] Finalised agent input/output contracts.
-   [ ] Finalised workflow discovery and test-data lifecycle.
-   [ ] Finalised concurrency-verification strategy.
-   [ ] Finalised report severity and scoring rules.
-   [ ] Validated capacity through controlled performance tests.

------------------------------------------------------------------------

## 14. Next Formal Design Activity

The next activity in the original project roadmap is **Use Case
Design**. It should identify the actors, define their interactions with
TestPilot AI, document the use cases, and create a use-case diagram
before proceeding to later design stages.
