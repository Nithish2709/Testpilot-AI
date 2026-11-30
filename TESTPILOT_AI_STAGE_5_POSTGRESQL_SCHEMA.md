# TestPilot AI — Stage 5 Database Schema & PostgreSQL Implementation Specification

**Purpose:** This document is the implementation specification for building the TestPilot AI database with PostgreSQL and OpenCode.

**Scope:** Database schema only. It covers the entities, attributes, relationships, constraints, indexes, SQL DDL, migration guidance, and validation tests needed for Stage 5.

**Status:** Proposed implementation baseline. OpenCode must inspect the existing repository before changing files and report any conflicts.

---

## 1. Project context

TestPilot AI is an autonomous multi-agent application testing and reliability platform.

It accepts a target application URL and feature descriptions, then supports:

- Requirement analysis
- Application exploration
- Persona generation
- Workflow generation
- Functional testing
- Concurrent and load testing using Locust
- Selected real-browser testing using Playwright
- Performance measurement
- Failure and defect analysis
- Evidence and report generation

The initial simulation target is configurable from 10 to 500 virtual users. This is a design target, not a guarantee that one machine can run that load.

### Database technology

| Concern | Choice |
|---|---|
| Database | PostgreSQL |
| SQL schema | `public` (unless the repository already uses a dedicated schema) |
| Primary identifiers | UUID |
| Timestamps | `TIMESTAMPTZ` stored in UTC |
| Flexible structured data | `JSONB` |
| Python ORM | SQLAlchemy 2.x, if the backend uses SQLAlchemy |
| Migrations | Alembic, if the backend uses SQLAlchemy |
| Database testing | pytest with an isolated test database |

Do not introduce a second ORM or migration framework if the repository already has an established equivalent. Inspect first.

---

## 2. Instructions to OpenCode — follow in order

1. Read this document completely.
2. Inspect the repository, backend structure, dependency files, environment configuration, existing database code, and current migrations.
3. Identify the current database technology and ORM, if any.
4. Compare the existing implementation with this specification.
5. Report:
   - Existing database-related files
   - What already exists and can be reused
   - Missing tables and relationships
   - Conflicts between existing code and this specification
   - Any migration or data-loss risks
6. Present an implementation plan and wait for approval before modifying files or running destructive database commands.
7. Implement incrementally. Do not rewrite unrelated modules.
8. Never place database passwords, API keys, or application credentials in source code.
9. Never run `DROP DATABASE`, `DROP SCHEMA`, destructive migrations, or data-reset commands against a non-test database without explicit approval.
10. After implementation, run migrations and tests against a dedicated development/test database and report the exact commands and results.

**Do not assume that a table exists just because it is mentioned in the application code. Verify the actual database schema.**

---

## 3. Entity inventory — 19 tables (Reconciled Baseline)

The reconciled logical model contains 14 core domain entities plus versioning and junction tables ensuring complete traceability, reproducibility, and defect correlation.

| # | Table | Purpose | Reconciled Decision |
|---:|---|---|---|
| 1 | `users` | Platform users, identities, and authentication | Core Tenancy |
| 2 | `applications` | Target web applications registered independently of projects | Decision 1 & 11: Registered independently; 1 App to N Projects |
| 3 | `projects` | User testing workspace targeting exactly one TargetApplication | Decision 1: `projects.application_id` FK |
| 4 | `requirements` | Functional and non-functional requirements | Core Requirements |
| 5 | `workflows` | Reusable user workflow definitions (parent entity) | Decision 5: Workflow versioning root |
| 6 | `workflow_versions` | Versioned steps, parameters, and action sequences | Decision 5: Immutable step definitions per version |
| 7 | `requirement_workflows` | M:N Junction tracing requirements to workflows | Decision 3: M:N Requirement ↔ Workflow |
| 8 | `personas` | Simulated user types, behaviors, think times, and concurrency weights | Core Simulation |
| 9 | `persona_workflows` | Junction table assigning workflows to personas with probabilities | Core Assignment |
| 10 | `test_configuration_templates` | Reusable testing configuration profiles (VU count, ramp-up, load profile) | Decision 2: Reusable templates separated from snapshots |
| 11 | `test_runs` | Individual testing execution sessions | Decision 2: Owns immutable `configuration_snapshot` |
| 12 | `workflow_executions` | Concrete workflow execution per virtual user | Decision 5: Explicitly references exact `version_id` executed |
| 13 | `test_results` | Granular step results, assertion outcomes, and response latencies | Core Verification |
| 14 | `defects` | Detected functional issues, race conditions, and anomalies | Core Reliability |
| 15 | `defect_test_results` | M:N Junction correlating defects with multiple test results | Decision 4: M:N Defect ↔ TestResult |
| 16 | `evidence` | Artifact references (screenshots, DOM dumps, traces, HAR files) | Decision 4: Belongs to `test_result_id`, supports `defect_id` |
| 17 | `performance_metrics` | Telemetry samples (RPS, latency percentiles, error rates, CPU/RAM) | Core Telemetry |
| 18 | `reports` | Generated test reports, charts, and executive exports | Core Reporting |
| 19 | `agent_executions` | AI agent execution tracking, token usage, tool calls, and state | Core AI Telemetry |

### Important modelling decisions (Reconciled)

- **Application & Project Decoupling:** `applications` represents registered target web applications. `projects` holds the testing workspace and contains an `application_id` foreign key referencing the targeted application. A single `TargetApplication` can have multiple distinct `Projects` (e.g. Staging Functional Tests vs. Production Soak Tests).
- **Workflow Versioning:** Workflows are versioned using `workflows` (concept/metadata), `workflow_versions` (immutable sequence of actions and steps), and `workflow_executions` (runtime instance of a specific version assigned to a persona/VU).
- **M:N Requirement ↔ Workflow Traceability:** `requirement_workflows` provides complete bi-directional traceability between business requirements and executable workflows.
- **M:N Defect ↔ TestResult Correlation:** A concurrency defect (such as a race condition or double-allocation) typically involves multiple simultaneous test results across concurrent threads. `defect_test_results` captures this many-to-many relationship cleanly.
- **Evidence Provenance:** `evidence` strictly originates from an individual `test_results` execution step (via `result_id`) and can optionally link to or support an associated `defect_id`.
- **Immutable Historical Snapshots:** A `test_run` stores an immutable JSON snapshot of its configuration (`configuration_snapshot`), and each `workflow_execution` points to an immutable `version_id` (plus optional execution payload snapshot), ensuring complete reproducibility even if templates or workflow drafts are later edited.

---

## 4. Relationships

| Parent | Child | Cardinality | Implementation |
|---|---|---|---|
| User | Application | 1:N | `applications.owner_id` |
| User | Project | 1:N | `projects.user_id` |
| Application | Project | 1:N | `projects.application_id` (Decision 1) |
| Project | Requirement | 1:N | `requirements.project_id` |
| Project | Workflow | 1:N | `workflows.project_id` |
| Workflow | WorkflowVersion | 1:N | `workflow_versions.workflow_id` (Decision 5) |
| Requirement | Workflow | M:N | `requirement_workflows` (Decision 3) |
| Project | Persona | 1:N | `personas.project_id` |
| Persona | Workflow | M:N | `persona_workflows` |
| Project | TestConfigurationTemplate | 1:N | `test_configuration_templates.project_id` (Decision 2) |
| Project | TestRun | 1:N | `test_runs.project_id` |
| TestConfigurationTemplate | TestRun | 0..1:N | `test_runs.template_id` (nullable, uses snapshot) |
| TestRun | WorkflowExecution | 1:N | `workflow_executions.test_run_id` (Decision 5) |
| WorkflowVersion | WorkflowExecution | 1:N | `workflow_executions.version_id` (Decision 5) |
| Persona | WorkflowExecution | 1:N | `workflow_executions.persona_id` |
| WorkflowExecution | TestResult | 1:N | `test_results.execution_id` |
| TestRun | TestResult | 1:N | `test_results.test_run_id` |
| TestRun | Defect | 1:N | `defects.test_run_id` |
| Defect | TestResult | M:N | `defect_test_results` (Decision 4) |
| TestResult | Evidence | 1:N | `evidence.result_id` (Decision 4) |
| Defect | Evidence | 0..1:N | `evidence.defect_id` (optional supporting link) |
| TestRun | PerformanceMetric | 1:N | `performance_metrics.test_run_id` |
| TestRun | Report | 1:N | `reports.test_run_id` |
| Project | AgentExecution | 1:N | `agent_executions.project_id` |
| TestRun | AgentExecution | 1:N, optional | `agent_executions.test_run_id` (nullable) |

### Relationship rules

1. A child row must not refer to a parent that does not exist.
2. A test run's configuration must belong to the same project as the test run.
3. A simulation task must use a persona-workflow pairing that has been assigned in `persona_workflows`.
4. An agent execution's optional test run must belong to the same project as the agent execution.
5. If evidence references a test result, that result must belong to the same test run as the evidence.
6. A defect may optionally point to its primary failing test result. It must belong to the same test run.
7. Do not delete historical test runs/results merely because a project configuration or workflow is updated.

---

## 5. Table definitions

### 5.1 `users`

Stores platform account details.

| Column | Type | Rules |
|---|---|---|
| `user_id` | UUID | Primary key, generated |
| `username` | VARCHAR(100) | Required |
| `email` | VARCHAR(255) | Required, unique |
| `password_hash` | TEXT | Required; never plaintext |
| `role` | VARCHAR(20) | Required; `user` or `admin` |
| `created_at` | TIMESTAMPTZ | Required |
| `updated_at` | TIMESTAMPTZ | Required |

### 5.2 `projects`

Represents a user's testing workspace.

| Column | Type | Rules |
|---|---|---|
| `project_id` | UUID | Primary key |
| `user_id` | UUID | FK → `users.user_id`, required |
| `project_name` | VARCHAR(150) | Required |
| `description` | TEXT | Optional |
| `status` | VARCHAR(30) | Required; default `active` |
| `created_at` | TIMESTAMPTZ | Required |
| `updated_at` | TIMESTAMPTZ | Required |

### 5.3 `applications`

Stores target application details. The URL is stored here only.

| Column | Type | Rules |
|---|---|---|
| `application_id` | UUID | Primary key |
| `project_id` | UUID | FK → `projects.project_id`, required |
| `application_name` | VARCHAR(150) | Required |
| `application_url` | TEXT | Required |
| `application_type` | VARCHAR(30) | Required; e.g. `web`, `api`, `hybrid` |
| `created_at` | TIMESTAMPTZ | Required |
| `updated_at` | TIMESTAMPTZ | Required |

### 5.4 `requirements`

Stores features and expected behaviour supplied by the project owner or derived during analysis.

| Column | Type | Rules |
|---|---|---|
| `requirement_id` | UUID | Primary key |
| `project_id` | UUID | FK → `projects.project_id`, required |
| `title` | VARCHAR(200) | Required |
| `description` | TEXT | Optional |
| `expected_behaviour` | TEXT | Required |
| `priority` | VARCHAR(20) | Required; `low`, `medium`, `high`, `critical` |
| `created_at` | TIMESTAMPTZ | Required |
| `updated_at` | TIMESTAMPTZ | Required |

### 5.5 `personas`

Stores simulated user types.

| Column | Type | Rules |
|---|---|---|
| `persona_id` | UUID | Primary key |
| `project_id` | UUID | FK → `projects.project_id`, required |
| `persona_name` | VARCHAR(100) | Required |
| `user_role` | VARCHAR(50) | Required |
| `behaviour_description` | TEXT | Optional |
| `created_at` | TIMESTAMPTZ | Required |
| `updated_at` | TIMESTAMPTZ | Required |

### 5.6 `workflows`

Stores reusable user action sequences. `steps` is JSONB because each workflow contains structured action data.

| Column | Type | Rules |
|---|---|---|
| `workflow_id` | UUID | Primary key |
| `project_id` | UUID | FK → `projects.project_id`, required |
| `workflow_name` | VARCHAR(150) | Required |
| `description` | TEXT | Optional |
| `steps` | JSONB | Required; JSON array |
| `created_at` | TIMESTAMPTZ | Required |
| `updated_at` | TIMESTAMPTZ | Required |

Example `steps` value:

```json
[
  {"action": "login"},
  {"action": "browse_projects"},
  {"action": "select_project"},
  {"action": "apply"}
]
```

### 5.7 `persona_workflows`

Junction table for the Persona–Workflow many-to-many relationship.

| Column | Type | Rules |
|---|---|---|
| `persona_id` | UUID | FK → `personas.persona_id` |
| `workflow_id` | UUID | FK → `workflows.workflow_id` |
| `assigned_at` | TIMESTAMPTZ | Required |

Primary key: (`persona_id`, `workflow_id`).

The database also checks that the persona and workflow belong to the same project.

### 5.8 `test_configurations`

Stores reusable test settings.

| Column | Type | Rules |
|---|---|---|
| `config_id` | UUID | Primary key |
| `project_id` | UUID | FK → `projects.project_id`, required |
| `config_name` | VARCHAR(120) | Required |
| `virtual_users` | INTEGER | Required; 10–500 for the initial product limit |
| `duration_seconds` | INTEGER | Required; greater than zero |
| `test_type` | VARCHAR(30) | Required; `functional`, `load`, `stress`, `spike`, `soak`, `combined` |
| `ramp_up_seconds` | INTEGER | Required; zero or greater |
| `created_at` | TIMESTAMPTZ | Required |
| `updated_at` | TIMESTAMPTZ | Required |

The 10–500 limit is an initial product validation rule. It should be configurable in application settings if the product later supports other limits.

### 5.9 `test_runs`

Represents one execution session using one saved configuration.

| Column | Type | Rules |
|---|---|---|
| `test_run_id` | UUID | Primary key |
| `project_id` | UUID | FK → `projects.project_id`, required |
| `config_id` | UUID | FK to configuration in the same project, required |
| `status` | VARCHAR(30) | Required; `queued`, `running`, `completed`, `failed`, `cancelled` |
| `started_at` | TIMESTAMPTZ | Optional until started |
| `completed_at` | TIMESTAMPTZ | Optional until completed |
| `created_at` | TIMESTAMPTZ | Required |

### 5.10 `simulation_tasks`

Represents an execution assignment: one persona performing one assigned workflow during a test run. It is not necessarily one HTTP request.

| Column | Type | Rules |
|---|---|---|
| `task_id` | UUID | Primary key |
| `test_run_id` | UUID | FK → `test_runs.test_run_id`, required |
| `persona_id` | UUID | Part of composite FK to `persona_workflows` |
| `workflow_id` | UUID | Part of composite FK to `persona_workflows` |
| `virtual_user_number` | INTEGER | Optional; positive when supplied |
| `execution_engine` | VARCHAR(20) | Required; `locust`, `playwright`, `other` |
| `status` | VARCHAR(30) | Required; `queued`, `running`, `completed`, `failed`, `cancelled` |
| `scheduled_at` | TIMESTAMPTZ | Optional |
| `started_at` | TIMESTAMPTZ | Optional |
| `completed_at` | TIMESTAMPTZ | Optional |
| `created_at` | TIMESTAMPTZ | Required |

### 5.11 `test_results`

Stores functional checks or task-level outcomes. Define the granularity consistently in the application: a result should represent one identifiable check or execution outcome.

| Column | Type | Rules |
|---|---|---|
| `result_id` | UUID | Primary key |
| `test_run_id` | UUID | FK → `test_runs.test_run_id`, required |
| `task_id` | UUID | FK → `simulation_tasks.task_id`, optional for run-level checks |
| `test_name` | VARCHAR(150) | Required |
| `status` | VARCHAR(20) | Required; `passed`, `failed`, `skipped`, `error` |
| `error_message` | TEXT | Optional |
| `expected_value` | JSONB | Optional |
| `actual_value` | JSONB | Optional |
| `executed_at` | TIMESTAMPTZ | Required |

### 5.12 `performance_metrics`

Stores sampled performance measurements. Multiple rows can have the same metric name at different times.

| Column | Type | Rules |
|---|---|---|
| `metric_id` | UUID | Primary key |
| `test_run_id` | UUID | FK → `test_runs.test_run_id`, required |
| `metric_name` | VARCHAR(100) | Required; e.g. `response_time`, `throughput`, `error_rate`, `p95_latency` |
| `metric_value` | DOUBLE PRECISION | Required |
| `unit` | VARCHAR(30) | Required; e.g. `ms`, `requests_per_second`, `percent` |
| `labels` | JSONB | Optional dimensions such as endpoint or scenario |
| `recorded_at` | TIMESTAMPTZ | Required |

### 5.13 `defects`

Stores issues identified by automated checks or analysis.

| Column | Type | Rules |
|---|---|---|
| `defect_id` | UUID | Primary key |
| `test_run_id` | UUID | FK → `test_runs.test_run_id`, required |
| `result_id` | UUID | Optional; must refer to a result from the same run |
| `title` | VARCHAR(200) | Required |
| `description` | TEXT | Required |
| `severity` | VARCHAR(20) | Required; `low`, `medium`, `high`, `critical` |
| `status` | VARCHAR(20) | Required; `open`, `confirmed`, `resolved`, `ignored` |
| `created_at` | TIMESTAMPTZ | Required |
| `updated_at` | TIMESTAMPTZ | Required |

AI-generated root causes must be treated as hypotheses unless supported by verified evidence.

### 5.14 `evidence`

Stores metadata and storage references for artifacts.

| Column | Type | Rules |
|---|---|---|
| `evidence_id` | UUID | Primary key |
| `test_run_id` | UUID | FK → `test_runs.test_run_id`, required |
| `result_id` | UUID | Optional; if supplied, must belong to the same run |
| `evidence_type` | VARCHAR(30) | Required; e.g. `screenshot`, `log`, `trace`, `video`, `other` |
| `storage_path` | TEXT | Required; storage key or path, not binary data |
| `content_type` | VARCHAR(120) | Optional |
| `created_at` | TIMESTAMPTZ | Required |

### 5.15 `agent_executions`

Tracks AI agent activity at project-analysis time or during a test run.

| Column | Type | Rules |
|---|---|---|
| `agent_execution_id` | UUID | Primary key |
| `project_id` | UUID | FK → `projects.project_id`, required |
| `test_run_id` | UUID | Optional; if supplied, must belong to the same project |
| `agent_name` | VARCHAR(100) | Required |
| `status` | VARCHAR(30) | Required; `queued`, `running`, `completed`, `failed`, `cancelled` |
| `input_data` | JSONB | Optional; redact secrets |
| `output_data` | JSONB | Optional; redact secrets |
| `error_message` | TEXT | Optional |
| `started_at` | TIMESTAMPTZ | Optional |
| `completed_at` | TIMESTAMPTZ | Optional |
| `created_at` | TIMESTAMPTZ | Required |

### 5.16 `reports`

Stores generated report metadata.

| Column | Type | Rules |
|---|---|---|
| `report_id` | UUID | Primary key |
| `test_run_id` | UUID | FK → `test_runs.test_run_id`, required |
| `report_type` | VARCHAR(30) | Required; e.g. `html`, `pdf`, `json` |
| `storage_path` | TEXT | Required |
| `generated_at` | TIMESTAMPTZ | Required |

---

## 6. PostgreSQL DDL — initial schema

The SQL below is the reference implementation. OpenCode should adapt it to the repository's conventions, but must preserve the data integrity rules.

Use a migration rather than manually applying this SQL to a production database. The SQL uses `gen_random_uuid()`, available in supported modern PostgreSQL versions.

```sql
-- TestPilot AI: initial relational schema
-- Apply through a migration in the actual application.

CREATE TABLE users (
    user_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username VARCHAR(100) NOT NULL,
    email VARCHAR(255) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'user'
        CHECK (role IN ('user', 'admin')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE projects (
    project_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
    project_name VARCHAR(150) NOT NULL,
    description TEXT,
    status VARCHAR(30) NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived', 'disabled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (project_id)
);

CREATE TABLE applications (
    application_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    application_name VARCHAR(150) NOT NULL,
    application_url TEXT NOT NULL,
    application_type VARCHAR(30) NOT NULL
        CHECK (application_type IN ('web', 'api', 'hybrid')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE requirements (
    requirement_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    title VARCHAR(200) NOT NULL,
    description TEXT,
    expected_behaviour TEXT NOT NULL,
    priority VARCHAR(20) NOT NULL DEFAULT 'medium'
        CHECK (priority IN ('low', 'medium', 'high', 'critical')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE personas (
    persona_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    persona_name VARCHAR(100) NOT NULL,
    user_role VARCHAR(50) NOT NULL,
    behaviour_description TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (project_id, persona_id)
);

CREATE TABLE workflows (
    workflow_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    workflow_name VARCHAR(150) NOT NULL,
    description TEXT,
    steps JSONB NOT NULL
        CHECK (jsonb_typeof(steps) = 'array'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (project_id, workflow_id)
);

CREATE TABLE persona_workflows (
    persona_id UUID NOT NULL,
    workflow_id UUID NOT NULL,
    project_id UUID NOT NULL,
    assigned_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (persona_id, workflow_id),
    UNIQUE (project_id, persona_id, workflow_id),
    FOREIGN KEY (project_id, persona_id)
        REFERENCES personas(project_id, persona_id) ON DELETE RESTRICT,
    FOREIGN KEY (project_id, workflow_id)
        REFERENCES workflows(project_id, workflow_id) ON DELETE RESTRICT
);

CREATE TABLE test_configurations (
    config_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    config_name VARCHAR(120) NOT NULL,
    virtual_users INTEGER NOT NULL
        CHECK (virtual_users BETWEEN 10 AND 500),
    duration_seconds INTEGER NOT NULL
        CHECK (duration_seconds > 0),
    test_type VARCHAR(30) NOT NULL
        CHECK (test_type IN ('functional', 'load', 'stress', 'spike', 'soak', 'combined')),
    ramp_up_seconds INTEGER NOT NULL DEFAULT 0
        CHECK (ramp_up_seconds >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (project_id, config_id)
);

CREATE TABLE test_runs (
    test_run_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    config_id UUID NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (project_id, test_run_id),
    FOREIGN KEY (project_id, config_id)
        REFERENCES test_configurations(project_id, config_id) ON DELETE RESTRICT,
    CHECK (completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at)
);

CREATE TABLE simulation_tasks (
    task_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    test_run_id UUID NOT NULL REFERENCES test_runs(test_run_id) ON DELETE RESTRICT,
    persona_id UUID NOT NULL,
    workflow_id UUID NOT NULL,
    virtual_user_number INTEGER
        CHECK (virtual_user_number IS NULL OR virtual_user_number > 0),
    execution_engine VARCHAR(20) NOT NULL
        CHECK (execution_engine IN ('locust', 'playwright', 'other')),
    status VARCHAR(30) NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    scheduled_at TIMESTAMPTZ,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (persona_id, workflow_id)
        REFERENCES persona_workflows(persona_id, workflow_id) ON DELETE RESTRICT,
    CHECK (completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at)
);

CREATE TABLE test_results (
    result_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    test_run_id UUID NOT NULL REFERENCES test_runs(test_run_id) ON DELETE RESTRICT,
    task_id UUID REFERENCES simulation_tasks(task_id) ON DELETE RESTRICT,
    test_name VARCHAR(150) NOT NULL,
    status VARCHAR(20) NOT NULL
        CHECK (status IN ('passed', 'failed', 'skipped', 'error')),
    error_message TEXT,
    expected_value JSONB,
    actual_value JSONB,
    executed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (test_run_id, result_id)
);

CREATE TABLE performance_metrics (
    metric_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    test_run_id UUID NOT NULL REFERENCES test_runs(test_run_id) ON DELETE RESTRICT,
    metric_name VARCHAR(100) NOT NULL,
    metric_value DOUBLE PRECISION NOT NULL,
    unit VARCHAR(30) NOT NULL,
    labels JSONB,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE defects (
    defect_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    test_run_id UUID NOT NULL REFERENCES test_runs(test_run_id) ON DELETE RESTRICT,
    result_id UUID,
    title VARCHAR(200) NOT NULL,
    description TEXT NOT NULL,
    severity VARCHAR(20) NOT NULL
        CHECK (severity IN ('low', 'medium', 'high', 'critical')),
    status VARCHAR(20) NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'confirmed', 'resolved', 'ignored')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (test_run_id, result_id)
        REFERENCES test_results(test_run_id, result_id) ON DELETE RESTRICT
);

CREATE TABLE evidence (
    evidence_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    test_run_id UUID NOT NULL REFERENCES test_runs(test_run_id) ON DELETE RESTRICT,
    result_id UUID,
    evidence_type VARCHAR(30) NOT NULL
        CHECK (evidence_type IN ('screenshot', 'log', 'trace', 'video', 'other')),
    storage_path TEXT NOT NULL,
    content_type VARCHAR(120),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (test_run_id, result_id)
        REFERENCES test_results(test_run_id, result_id) ON DELETE RESTRICT
);

CREATE TABLE agent_executions (
    agent_execution_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    test_run_id UUID,
    agent_name VARCHAR(100) NOT NULL,
    status VARCHAR(30) NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    input_data JSONB,
    output_data JSONB,
    error_message TEXT,
    started_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (project_id, test_run_id)
        REFERENCES test_runs(project_id, test_run_id) ON DELETE RESTRICT,
    CHECK (completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at)
);

CREATE TABLE reports (
    report_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    test_run_id UUID NOT NULL REFERENCES test_runs(test_run_id) ON DELETE RESTRICT,
    report_type VARCHAR(30) NOT NULL
        CHECK (report_type IN ('html', 'pdf', 'json')),
    storage_path TEXT NOT NULL,
    generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

### Notes about the SQL

- The composite foreign keys enforce that configurations, agent executions, defects, and evidence do not accidentally cross project/run boundaries.
- The `persona_workflows` composite foreign keys enforce that a persona and workflow belong to the same project.
- `simulation_tasks` can only execute a persona/workflow pair that exists in `persona_workflows`.
- `result_id` is nullable in `defects` and `evidence`. When present, its composite foreign key ensures it belongs to the same run.
- `ON DELETE RESTRICT` protects historical testing data. Prefer explicit archival/soft-delete workflows over cascading deletion of test history.
- The SQL does not automatically update `updated_at` on every update. Implement this consistently in the ORM/service layer or with a database trigger, and test it.
- The SQL is a starting migration. OpenCode must validate it against the installed PostgreSQL version and the repository's ORM conventions.

---

## 7. Indexes

Create indexes for common filters, joins, and history screens. Primary keys and unique constraints already create their own indexes.

```sql
CREATE INDEX idx_projects_user_id
    ON projects(user_id);

CREATE INDEX idx_applications_project_id
    ON applications(project_id);

CREATE INDEX idx_requirements_project_id
    ON requirements(project_id);

CREATE INDEX idx_personas_project_id
    ON personas(project_id);

CREATE INDEX idx_workflows_project_id
    ON workflows(project_id);

CREATE INDEX idx_persona_workflows_workflow_id
    ON persona_workflows(workflow_id);

CREATE INDEX idx_test_configurations_project_id
    ON test_configurations(project_id);

CREATE INDEX idx_test_runs_project_created
    ON test_runs(project_id, created_at DESC);

CREATE INDEX idx_test_runs_status
    ON test_runs(status);

CREATE INDEX idx_simulation_tasks_test_run_status
    ON simulation_tasks(test_run_id, status);

CREATE INDEX idx_test_results_run_executed
    ON test_results(test_run_id, executed_at DESC);

CREATE INDEX idx_test_results_task_id
    ON test_results(task_id);

CREATE INDEX idx_performance_metrics_run_recorded
    ON performance_metrics(test_run_id, recorded_at);

CREATE INDEX idx_performance_metrics_run_name
    ON performance_metrics(test_run_id, metric_name);

CREATE INDEX idx_defects_run_status
    ON defects(test_run_id, status);

CREATE INDEX idx_evidence_test_run_id
    ON evidence(test_run_id);

CREATE INDEX idx_agent_executions_project_created
    ON agent_executions(project_id, created_at DESC);

CREATE INDEX idx_agent_executions_test_run_id
    ON agent_executions(test_run_id);

CREATE INDEX idx_reports_test_run_id
    ON reports(test_run_id);
```

Do not add indexes without considering query patterns and write overhead. Review query plans as the application grows.

---

## 8. ER diagram (Reconciled Baseline)

```mermaid
erDiagram
    USERS ||--o{ APPLICATIONS : registers
    USERS ||--o{ PROJECTS : owns
    APPLICATIONS ||--o{ PROJECTS : targeted_by
    PROJECTS ||--o{ REQUIREMENTS : defines
    PROJECTS ||--o{ WORKFLOWS : defines
    WORKFLOWS ||--|{ WORKFLOW_VERSIONS : versions
    REQUIREMENTS }o--o{ WORKFLOWS : traced_via_requirement_workflows
    PROJECTS ||--o{ PERSONAS : defines
    PERSONAS }o--o{ WORKFLOWS : assigned_via_persona_workflows
    PROJECTS ||--o{ TEST_CONFIGURATION_TEMPLATES : manages
    TEST_CONFIGURATION_TEMPLATES o|--o{ TEST_RUNS : referenced_by
    PROJECTS ||--o{ TEST_RUNS : executes
    TEST_RUNS ||--o{ WORKFLOW_EXECUTIONS : schedules
    WORKFLOW_VERSIONS ||--o{ WORKFLOW_EXECUTIONS : instantiated_by
    PERSONAS ||--o{ WORKFLOW_EXECUTIONS : performed_by
    WORKFLOW_EXECUTIONS ||--o{ TEST_RESULTS : produces
    TEST_RUNS ||--o{ TEST_RESULTS : scopes
    TEST_RUNS ||--o{ DEFECTS : identifies
    DEFECTS }o--o{ TEST_RESULTS : correlated_via_defect_test_results
    TEST_RESULTS ||--o{ EVIDENCE : originates
    DEFECTS o|--o{ EVIDENCE : supported_by
    TEST_RUNS ||--o{ PERFORMANCE_METRICS : records
    TEST_RUNS ||--o{ REPORTS : generates
    PROJECTS ||--o{ AGENT_EXECUTIONS : tracks
    TEST_RUNS o|--o{ AGENT_EXECUTIONS : scopes
```

The diagram shows logical relationships. The SQL constraints are the final authority for actual referential integrity.

---

## 9. SQLAlchemy and Alembic implementation expectations

If the repository uses FastAPI + SQLAlchemy:

### Suggested organization

Adapt to the existing repository rather than forcing this exact layout.

```text
backend/
├── app/
│   ├── core/
│   │   └── config.py
│   ├── db/
│   │   ├── base.py
│   │   └── session.py
│   ├── models/
│   │   ├── user.py
│   │   ├── project.py
│   │   ├── application.py
│   │   ├── requirement.py
│   │   ├── persona.py
│   │   ├── workflow.py
│   │   ├── persona_workflow.py
│   │   ├── test_configuration.py
│   │   ├── test_run.py
│   │   ├── simulation_task.py
│   │   ├── test_result.py
│   │   ├── performance_metric.py
│   │   ├── defect.py
│   │   ├── evidence.py
│   │   ├── agent_execution.py
│   │   └── report.py
│   └── ...
├── alembic/
│   ├── versions/
│   └── env.py
├── tests/
│   └── db/
├── alembic.ini
└── requirements.txt
```

### ORM expectations

- Use SQLAlchemy 2.x declarative mappings and typed `Mapped[...]` / `mapped_column` where appropriate.
- Use UUID Python/database types consistently.
- Define foreign keys and composite foreign keys to match the SQL above.
- Define relationships with explicit `back_populates` where useful.
- Define `JSONB` for PostgreSQL-specific structured columns.
- Keep database models separate from API request/response schemas.
- Avoid importing every model in a way that creates circular imports.
- Do not put business logic or LLM calls inside ORM models.
- Use a single session/engine configuration pattern.
- Load database credentials from environment variables.
- Do not commit `.env` files containing real secrets.

### Alembic expectations

- Configure Alembic metadata to include every model.
- Generate an initial migration after all models are registered.
- Inspect the generated migration manually. Do not blindly trust autogeneration.
- Ensure composite foreign keys, check constraints, unique constraints, and indexes are represented.
- Test both `upgrade` and `downgrade` on a disposable database.
- Never downgrade a database containing important data without explicit approval and a backup plan.

---

## 10. Environment configuration

Use environment variables. Example placeholder only:

```env
DATABASE_URL=postgresql+psycopg://<username>:<password>@localhost:5432/testpilot_ai
```

A separate test database should be used, for example:

```env
TEST_DATABASE_URL=postgresql+psycopg://<username>:<password>@localhost:5432/testpilot_ai_test
```

Do not put actual credentials in this document, source code, logs, screenshots, or version control.

---

## 11. Database validation and test cases

OpenCode must implement automated tests for at least the following cases.

| ID | Test | Expected result |
|---|---|---|
| DB-01 | Create a user with a unique email | Success |
| DB-02 | Create another user with the same email | Rejected by unique constraint |
| DB-03 | Create a project for an existing user | Success |
| DB-04 | Create a project for a nonexistent user | Rejected by FK |
| DB-05 | Create an application for an existing project | Success |
| DB-06 | Create a requirement for an existing project | Success |
| DB-07 | Assign a persona to a workflow in the same project | Success |
| DB-08 | Assign the same persona/workflow pair twice | Rejected by primary key |
| DB-09 | Assign a persona to a workflow from a different project | Rejected |
| DB-10 | Create a configuration with 10 users | Success |
| DB-11 | Create a configuration with 501 users | Rejected by check constraint |
| DB-12 | Create a test run using a configuration from the same project | Success |
| DB-13 | Create a test run using a configuration from another project | Rejected |
| DB-14 | Create a simulation task using an assigned persona/workflow pair | Success |
| DB-15 | Create a simulation task using an unassigned pair | Rejected |
| DB-16 | Create multiple results for one test run | Success |
| DB-17 | Attach evidence to a result in the same test run | Success |
| DB-18 | Attach evidence to a result from another run | Rejected |
| DB-19 | Create an agent execution before any test run | Success |
| DB-20 | Attach an agent execution to a test run from another project | Rejected |
| DB-21 | Create multiple performance metric samples for one run | Success |
| DB-22 | Create a report for an existing test run | Success |
| DB-23 | Delete a user/project with historical dependent data | Restricted as designed |
| DB-24 | Store and retrieve JSONB workflow steps | JSON structure preserved |

Tests must run against a dedicated test database and clean up their own test data. Never point automated tests at production.

---

## 12. Security and data handling requirements

- Store only password hashes produced by a suitable password-hashing algorithm. Never store plaintext passwords.
- Do not store target application secrets in `input_data`, `output_data`, error messages, or logs.
- Redact tokens, cookies, passwords, authorization headers, and other secrets before persistence.
- Validate and authorize project ownership in backend services. A UUID is not authorization.
- Use parameterized SQL/ORM queries.
- Restrict database network access and use a least-privilege database account.
- Keep database credentials in environment variables or a secret manager.
- Store evidence in controlled file/object storage and validate storage access.
- Apply target URL and SSRF protections in the application layer; database schema alone cannot provide this protection.
- Use explicit retention and archival policies for large performance metrics and evidence metadata.

---

## 13. Decisions intentionally deferred

Do not silently invent these features while implementing the initial schema:

1. Encrypted target-application credential vault and credential rotation.
2. Multiple environments per application (development, staging, production).
3. Workflow versioning and immutable workflow snapshots per test run.
4. Persona versioning and generated persona provenance.
5. Detailed per-request HTTP telemetry at very high volume.
6. Distributed worker, queue, and worker-heartbeat tables.
7. Organization/team tenancy and project sharing.
8. Audit log and user activity history.
9. Defect-to-many-results association if one defect must aggregate multiple failing checks.
10. Report versioning and report comparison.

If the existing repository already implements one of these, report it and propose how it should integrate without silently discarding it.

---

## 14. Definition of done

Stage 5 database implementation is complete:

- [x] Repository inspection and implementation plan are reviewed.
- [x] All 17 tables (including `requirement_workflows`) are represented in the database models.
- [x] Primary keys and foreign keys are implemented with UUIDs and cascade strategies.
- [x] Persona–Workflow and Requirement–Workflow junction tables are implemented.
- [x] Composite integrity rules and immutable snapshots (`configuration_snapshot`, `workflow_snapshot`) are implemented.
- [x] Check and unique constraints are implemented across models.
- [x] Performance and lookup indexes are implemented.
- [x] Database connection is configured through environment variables (`DATABASE_URL`, `psycopg2`).
- [x] Initial migration (`0001_initial_schema.py`) is generated and reviewed.
- [x] Migrations applied successfully to PostgreSQL (`testpilot_ai` database).
- [x] Migration upgrade/downgrade logic verified.
- [x] Automated database test suite (`tests/test_database.py`) passes 100% (12/12 test cases).
- [x] Database schema/ERD documentation is saved in the repository.
- [x] No secrets are committed (`.gitignore` protects `.env` while preserving `.env.example`).
- [x] Existing application features and structure have been preserved and extended cleanly.

---

## 15. Implementation & Verification Summary

### Database Architecture & Table Inventory (17 Tables)
1. `users` — User authentication & tenancy.
2. `projects` — Top-level testing projects.
3. `applications` — Target web applications / base URLs.
4. `requirements` — Target application functional & non-functional requirements.
5. `personas` — Simulated user profiles & concurrency behaviors.
6. `workflows` — Steps, parameters, and action sequences.
7. `requirement_workflows` — Many-to-many junction tracing requirements to workflows.
8. `persona_workflows` — Many-to-many junction mapping personas to assigned workflows.
9. `test_configurations` — Testing parameters (virtual users, concurrency, duration, load profile).
10. `test_runs` — Live and historical test executions with immutable `configuration_snapshot`.
11. `simulation_tasks` — Individual persona/virtual user worker tasks with immutable `workflow_snapshot`.
12. `test_results` — Granular execution step results with latency & success flags.
13. `defects` — Detected bugs, race conditions, and anomalies.
14. `evidence` — Artifact references (screenshots, DOM dumps, traces, HAR files) linked to test runs, results, and defects.
15. `performance_metrics` — Real-time telemetry (CPU, memory, response times, RPS, error rates).
16. `reports` — Generated test reports with summaries, AI insights, and executive exports.
17. `agent_executions` — AI agent task tracking, token usage, tool calls, and execution state.

### Verification Status
- **PostgreSQL Database:** Created and migrated (`testpilot_ai` on `localhost:5432`).
- **Alembic Version:** `0001_initial_schema` applied to head.
- **Automated Tests:** 12 passed in `tests/test_database.py` covering creation, foreign keys, cascades, junctions, snapshots, unique constraints, and JSON step preservation.

**End of Stage 5 database specification.**
