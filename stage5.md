# TestPilot AI — Stage 5: Database Design & Development Prompt

## 1. Your Role

Act as a senior PostgreSQL database architect and Python backend engineer.

Your task is to complete **Stage 5 — Database Design and Development** for TestPilot AI.

Focus ONLY on the database layer in this stage. Do not start frontend development, AI-agent implementation, Locust execution, Playwright automation, or unrelated API features.

Work with the existing repository. Inspect it before making changes. Preserve existing code and conventions.

---

## 2. Project Context

**Project:** TestPilot AI  
**Product type:** Autonomous multi-agent application testing and reliability platform.

TestPilot AI accepts an authorized web application's URL and feature descriptions. It analyzes requirements, explores the application, generates user personas and workflows, executes functional and performance tests using a hybrid Locust + Playwright approach, analyzes results, and generates reports.

The database must persist:

- Users and projects.
- Target applications and requirements.
- Generated personas and workflows.
- Persona-to-workflow assignments.
- Test configurations and test runs.
- Simulation tasks and execution results.
- Performance metric samples.
- Defects and supporting evidence.
- AI agent execution history.
- Generated reports.

### Current proposed technology

- Database: PostgreSQL
- Backend: Python + FastAPI
- ORM: Use the ORM already present in the repository. If none exists, recommend SQLAlchemy 2.x with Alembic migrations before implementing.
- Database access: Use environment-based configuration.
- JSON data: PostgreSQL `JSONB` where structured, evolving data is appropriate.

Do not change the project's technology stack without explaining the reason and getting approval.

---

## 3. Stage 5 Objective

Design, implement, and validate a normalized PostgreSQL database for TestPilot AI.

By the end of this stage, the repository should contain:

1. A reviewed Entity Relationship (ER) model.
2. Database tables and relationships.
3. Primary keys and foreign keys.
4. Unique, not-null, check, and other relevant constraints.
5. Indexes for common queries.
6. Database migration files.
7. ORM models, if the project uses an ORM.
8. Database connection/configuration.
9. A safe example environment file.
10. Tests that verify important database relationships and constraints.
11. Documentation explaining the schema and how to create/update the database.

Do not mark the stage complete until migrations and database tests have actually been run successfully, or clearly state what could not be run and why.

---

## 4. Proposed Entities

The initial database model contains these entities:

1. `users`
2. `projects`
3. `applications`
4. `requirements`
5. `personas`
6. `workflows`
7. `persona_workflows` — junction table
8. `test_configurations`
9. `test_runs`
10. `simulation_tasks`
11. `test_results`
12. `performance_metrics`
13. `defects`
14. `evidence`
15. `agent_executions`
16. `reports`

Use consistent table and column naming conventions. Prefer plural `snake_case` table names unless the existing repository follows another established convention.

---

## 5. Required Relationship Design

Implement the following relationships unless repository evidence or a documented product decision requires a change.

| Parent | Child | Relationship |
|---|---|---|
| User | Project | One-to-Many |
| Project | Application | One-to-Many |
| Project | Requirement | One-to-Many |
| Project | Persona | One-to-Many |
| Project | Workflow | One-to-Many |
| Project | TestConfiguration | One-to-Many |
| Project | TestRun | One-to-Many |
| Persona | Workflow | Many-to-Many through `persona_workflows` |
| TestConfiguration | TestRun | One-to-Many |
| TestRun | SimulationTask | One-to-Many |
| Persona | SimulationTask | One-to-Many |
| Workflow | SimulationTask | One-to-Many |
| TestRun | TestResult | One-to-Many |
| TestRun | PerformanceMetric | One-to-Many |
| TestRun | Defect | One-to-Many |
| TestRun | Evidence | One-to-Many |
| TestResult | Evidence | One-to-Many |
| Project | AgentExecution | One-to-Many |
| TestRun | AgentExecution | One-to-Many, optional for project-level executions |
| TestRun | Report | One-to-Many |

### Important: Persona–Workflow M:N

A persona can execute multiple workflows, and one workflow can be reused by multiple personas.

Create a junction table:

`persona_workflows`
- `persona_id` — FK to `personas.id`
- `workflow_id` — FK to `workflows.id`
- Optional assignment metadata only if justified.

Use a composite primary key on `(persona_id, workflow_id)` unless the existing codebase has a strong reason to use a surrogate key.

### Important: Application URL ownership

Do not store the same target URL redundantly in both `projects` and `applications`.

Use this initial rule:
- `projects` stores project metadata.
- `applications` stores the target application name, URL, and application type.
- A project may contain one or more applications.
- If product requirements later enforce one application per project, that can be expressed with a unique constraint on `applications.project_id`; do not add that constraint without confirming the requirement.

### Important: Agent execution lifecycle

Some agents run before a test run exists. For example, requirement analysis, application exploration, persona generation, and workflow generation can happen at project setup time.

Therefore:
- `agent_executions.project_id` should be required.
- `agent_executions.test_run_id` should be nullable.
- A project-level agent execution has no test run.
- A test-run-level agent execution has both project and test-run references.
- Validate that a non-null `test_run_id` belongs to the same project.

### Important: Project and configuration consistency

A test run references a project and a test configuration. The configuration must belong to the same project.

If both `project_id` and `config_id` are stored in `test_runs`, enforce consistency using an appropriate composite unique key and composite foreign key, or another robust database-level approach. Do not rely only on application code if the database can enforce the rule.

### Important: SimulationTask meaning

For the MVP, define one `simulation_task` as one scheduled execution assignment of a persona running one workflow within a test run.

Consider fields such as:
- `task_id`
- `test_run_id`
- `persona_id`
- `workflow_id`
- `virtual_user_number` or another execution identifier, if needed
- `status`
- `scheduled_at`
- `started_at`
- `completed_at`

Do not add a field unless its meaning and use are clear. Document whether repeated virtual users create separate task rows.

### Important: TestResult granularity

Define `test_results` as an individual workflow/assertion/check outcome, not an entire test run summary.

A test run can generate many results. A simulation task can generate multiple results.

Suggested fields:
- `result_id`
- `test_run_id`
- `task_id`
- `test_name`
- `status`
- `error_message`
- `executed_at`
- Optional structured details in `JSONB` when justified.

If `test_run_id` is stored in both `test_results` and `simulation_tasks`, ensure the two references cannot point to different test runs. Use a database constraint where practical.

### Important: PerformanceMetric time series

One test run can generate many samples of the same metric.

Suggested fields:
- `metric_id`
- `test_run_id`
- `metric_name`
- `metric_value`
- `unit`
- `recorded_at`
- Optional `labels` or `metadata` as JSONB.

Do not impose uniqueness on `(test_run_id, metric_name)` because metrics are time-series samples.

### Important: Defect and Evidence links

For the MVP:
- A defect belongs to a test run.
- A defect may optionally reference its primary failing test result using nullable `result_id`.
- Evidence belongs to a test run and may reference a test result.
- Store screenshots, traces, logs, and large files outside PostgreSQL. Store only their storage path/URI and metadata in the database.

If the current repository already has a more complete evidence/defect relationship design, inspect and document it before changing it.

---

## 6. Suggested Attributes

Treat these as a starting point. Review types, nullability, defaults, and constraints before implementation.

### `users`
- `id` UUID primary key
- `username` VARCHAR(100)
- `email` VARCHAR(255), unique
- `password_hash` TEXT
- `role` VARCHAR(20)
- `created_at` TIMESTAMPTZ
- `updated_at` TIMESTAMPTZ

### `projects`
- `id` UUID primary key
- `user_id` UUID FK → users
- `project_name` VARCHAR(150)
- `description` TEXT
- `status` VARCHAR(30)
- `created_at` TIMESTAMPTZ
- `updated_at` TIMESTAMPTZ

### `applications`
- `id` UUID primary key
- `project_id` UUID FK → projects
- `application_name` VARCHAR(150)
- `application_url` TEXT
- `application_type` VARCHAR(30)
- `created_at` TIMESTAMPTZ
- `updated_at` TIMESTAMPTZ

### `requirements`
- `id` UUID primary key
- `project_id` UUID FK → projects
- `title` VARCHAR(200)
- `description` TEXT
- `expected_behaviour` TEXT
- `priority` VARCHAR(20)
- `created_at` TIMESTAMPTZ
- `updated_at` TIMESTAMPTZ

### `personas`
- `id` UUID primary key
- `project_id` UUID FK → projects
- `persona_name` VARCHAR(100)
- `user_role` VARCHAR(50)
- `behaviour_description` TEXT
- `created_at` TIMESTAMPTZ
- `updated_at` TIMESTAMPTZ

### `workflows`
- `id` UUID primary key
- `project_id` UUID FK → projects
- `workflow_name` VARCHAR(150)
- `description` TEXT
- `steps` JSONB
- `created_at` TIMESTAMPTZ
- `updated_at` TIMESTAMPTZ

Example `steps` JSONB value:

```json
{
  "steps": [
    {"action": "login"},
    {"action": "browse_projects"},
    {"action": "select_project"},
    {"action": "apply"}
  ]
}
```

Store valid JSON, validate its application-level structure, and document the expected workflow-step schema.

### `persona_workflows`
- `persona_id` UUID FK → personas
- `workflow_id` UUID FK → workflows
- Composite primary key `(persona_id, workflow_id)`

Ensure a persona and workflow assigned together belong to the same project. Use composite foreign keys or another robust database-level constraint if feasible.

### `test_configurations`
- `id` UUID primary key
- `project_id` UUID FK → projects
- `virtual_users` INTEGER
- `duration_seconds` INTEGER
- `test_type` VARCHAR(30)
- `ramp_up_seconds` INTEGER
- `created_at` TIMESTAMPTZ
- `updated_at` TIMESTAMPTZ

Initial product target is configurable from 10 to 500 virtual users. Keep validation configurable if the platform will later support different limits. At minimum, reject zero or negative values. Do not imply that 500 users are guaranteed on every deployment.

### `test_runs`
- `id` UUID primary key
- `project_id` UUID FK → projects
- `config_id` UUID FK → test_configurations
- `status` VARCHAR(30)
- `started_at` TIMESTAMPTZ, nullable before execution
- `completed_at` TIMESTAMPTZ, nullable before completion
- `created_at` TIMESTAMPTZ

Ensure configuration/project consistency.

### `simulation_tasks`
- `id` UUID primary key
- `test_run_id` UUID FK → test_runs
- `persona_id` UUID FK → personas
- `workflow_id` UUID FK → workflows
- `virtual_user_number` INTEGER, if needed
- `status` VARCHAR(30)
- `scheduled_at` TIMESTAMPTZ
- `started_at` TIMESTAMPTZ
- `completed_at` TIMESTAMPTZ

Ensure persona and workflow belong to the same project as the test run, and the pair exists in `persona_workflows`, if that is the approved execution rule.

### `test_results`
- `id` UUID primary key
- `test_run_id` UUID FK → test_runs
- `task_id` UUID FK → simulation_tasks
- `test_name` VARCHAR(150)
- `status` VARCHAR(20)
- `error_message` TEXT, nullable
- `details` JSONB, nullable
- `executed_at` TIMESTAMPTZ

Ensure the task belongs to the same test run.

### `performance_metrics`
- `id` UUID primary key
- `test_run_id` UUID FK → test_runs
- `metric_name` VARCHAR(100)
- `metric_value` DOUBLE PRECISION
- `unit` VARCHAR(30)
- `labels` JSONB, nullable
- `recorded_at` TIMESTAMPTZ

### `defects`
- `id` UUID primary key
- `test_run_id` UUID FK → test_runs
- `result_id` UUID FK → test_results, nullable
- `title` VARCHAR(200)
- `description` TEXT
- `severity` VARCHAR(20)
- `status` VARCHAR(20)
- `created_at` TIMESTAMPTZ
- `updated_at` TIMESTAMPTZ

### `evidence`
- `id` UUID primary key
- `test_run_id` UUID FK → test_runs
- `result_id` UUID FK → test_results, nullable
- `evidence_type` VARCHAR(30)
- `storage_path` TEXT
- `metadata` JSONB, nullable
- `created_at` TIMESTAMPTZ

### `agent_executions`
- `id` UUID primary key
- `project_id` UUID FK → projects
- `test_run_id` UUID FK → test_runs, nullable
- `agent_name` VARCHAR(100)
- `status` VARCHAR(30)
- `input_data` JSONB
- `output_data` JSONB, nullable
- `started_at` TIMESTAMPTZ
- `completed_at` TIMESTAMPTZ

### `reports`
- `id` UUID primary key
- `test_run_id` UUID FK → test_runs
- `report_type` VARCHAR(30)
- `storage_path` TEXT
- `generated_at` TIMESTAMPTZ

---

## 7. Constraints and Indexing

Review and implement appropriate database-level protections.

### Constraints

At minimum, consider:

- Unique user email.
- Required fields marked `NOT NULL`.
- Positive `virtual_users`.
- Positive `duration_seconds`.
- Non-negative `ramp_up_seconds`.
- Allowed values or suitable validation for statuses, roles, priorities, severities, and test types.
- Valid timestamp ordering, such as `completed_at >= started_at` when both exist.
- Foreign-key constraints for every relationship.
- Composite constraints needed to prevent cross-project references.
- Appropriate delete behaviour.

Choose `ON DELETE CASCADE`, `RESTRICT`, or `SET NULL` intentionally. Do not cascade-delete historical test results or evidence without a documented reason.

### Indexes

Consider indexes for:
- Foreign-key columns.
- `projects.user_id`.
- `applications.project_id`.
- `requirements.project_id`.
- `personas.project_id`.
- `workflows.project_id`.
- `test_configurations.project_id`.
- `test_runs.project_id`, `test_runs.config_id`, and `test_runs.status`.
- `simulation_tasks.test_run_id` and task status.
- `test_results.test_run_id`, `test_results.task_id`, and status.
- `performance_metrics.test_run_id`, `metric_name`, and `recorded_at`.
- `agent_executions.project_id`, `test_run_id`, and status.
- `reports.test_run_id`.

Avoid adding indexes indiscriminately. Explain indexes that are not obvious.

---

## 8. Security Requirements for the Database

- Store only password hashes, never plaintext passwords.
- Do not put real credentials in migration files, source code, logs, or `.env.example`.
- Use environment variables for connection settings.
- Add a `.gitignore` rule for `.env` and local secret files.
- Use a least-privilege database account for application access where practical.
- Do not log full connection strings or secrets.
- Do not store target-application passwords or tokens as ordinary plaintext columns.
- If credential storage is required in this stage, stop and propose a separate encrypted credential design for approval rather than implementing plaintext storage.
- Keep project-owned records isolated through correct foreign keys and future authorization checks.

---

## 9. Repository Inspection — Mandatory First Step

Before changing anything:

1. Print or inspect the repository tree.
2. Read `README.md`, `AGENTS.md`, and any development instructions.
3. Inspect backend source files and dependency manifests.
4. Inspect current database models, migrations, and connection code.
5. Inspect tests and test configuration.
6. Check Git status and preserve uncommitted user changes.
7. Identify whether SQLAlchemy, SQLModel, Django ORM, or another database layer is already in use.

Then report:
- Existing database technology and ORM.
- Existing tables/models and migrations.
- What can be reused.
- What is missing.
- Conflicts between current implementation and this Stage 5 specification.
- A proposed implementation plan.

**Do not overwrite existing models or migrations before explaining the impact.**

If the repository already contains a database design, compare it with this specification and propose a safe migration path.

---

## 10. Implementation Sequence

After repository inspection, implement in small steps.

### Step 1 — Finalize the ER model
- Confirm entities and relationships.
- Resolve URL ownership.
- Resolve project/configuration consistency.
- Resolve agent execution lifecycle.
- Resolve task/result granularity.
- Document any remaining assumptions.
- Produce an ER diagram in Mermaid in the documentation.

### Step 2 — Database setup
- Configure PostgreSQL connection using environment variables.
- Add or reuse the ORM.
- Add or reuse migration tooling.
- Create a safe `.env.example`.
- Ensure `.env` is ignored by Git.

### Step 3 — Implement models and constraints
- Implement all approved tables.
- Add primary keys, foreign keys, and relationships.
- Add composite keys and constraints.
- Add indexes.
- Use timezone-aware timestamps.
- Use UUID identifiers consistently.
- Use JSONB only for suitable structured data.

### Step 4 — Create migrations
- Generate the initial migration or incremental migrations as appropriate.
- Review generated SQL.
- Ensure migrations are reversible where practical.
- Never delete existing migration history to make a new migration work.

### Step 5 — Database tests
Test at least these cases:

1. A user can own multiple projects.
2. A project can have multiple requirements.
3. A project can have multiple personas and workflows.
4. The same workflow can be assigned to multiple personas.
5. Duplicate persona-workflow assignments are rejected.
6. A test configuration can be reused by multiple test runs.
7. A test run can have multiple simulation tasks.
8. A test run can have multiple test results.
9. A test run can have multiple performance metric samples with the same metric name.
10. A project-level agent execution can exist without a test run.
11. A test-run-level agent execution references a test run from the same project.
12. A test run cannot use a configuration from another project.
13. A simulation task cannot combine records from different projects.
14. A test result cannot reference a task from a different test run.
15. Invalid values such as negative virtual users or duration are rejected.

Use an isolated test database or transaction rollback strategy. Do not run destructive tests against a developer's normal database.

### Step 6 — Documentation
Create or update database documentation containing:
- ER diagram.
- Table descriptions.
- Relationship explanations.
- Important constraints and indexes.
- Environment setup.
- How to run migrations.
- How to run database tests.
- Known assumptions and limitations.

---

## 11. Acceptance Criteria

Stage 5 is complete only when:

- [ ] All approved entities are represented.
- [ ] All relationships are implemented correctly.
- [ ] Persona–Workflow M:N uses a junction table.
- [ ] Application URL is not redundantly stored.
- [ ] Agent executions support project-level and test-run-level lifecycle.
- [ ] Project/configuration consistency is enforced.
- [ ] Cross-project relationships are prevented where required.
- [ ] Constraints and indexes are reviewed.
- [ ] Database migrations exist and apply successfully.
- [ ] Database tests pass.
- [ ] Environment configuration contains no real secrets.
- [ ] Database documentation is complete.
- [ ] Actual verification results are reported.

If any criterion cannot be completed, state why. Do not mark it complete based on code inspection alone.

---

## 12. Required OpenCode Response Format

### First response — before coding

Return:

1. **Repository Inspection Summary**
2. **Current Database Implementation**
3. **Existing Models and Migrations**
4. **Gaps Against Stage 5**
5. **Design Decisions Requiring Approval**
6. **Proposed Files to Create or Modify**
7. **Step-by-Step Implementation Plan**

Then wait for approval.

### After approval — during implementation

For each step, report:

- What changed.
- Why it changed.
- Files created or modified.
- Important schema decisions.
- Commands executed.
- Test results.
- Remaining issues.

Do not silently proceed to the next major step if a design decision changes the schema.

### Final Stage 5 report

Provide:
- Final ER diagram.
- Final table list.
- Relationship summary.
- Migration status.
- Database test results.
- Commands for local setup.
- Known limitations.
- Confirmation of each acceptance criterion.

---

## 13. Scope Boundary

This prompt authorizes **Stage 5 database design and development only**.

Do not implement:
- React frontend.
- FastAPI business endpoints unrelated to database setup.
- LangGraph agents.
- Persona or workflow generation logic.
- Locust test execution.
- Playwright browser automation.
- Report-generation business logic.
- Monitoring infrastructure.

You may create the minimal database configuration and integration scaffolding required to verify the database layer.

**Start by inspecting the existing repository. Do not code until you have presented the inspection findings and implementation plan.**
