-- TestPilot AI: initial relational schema
-- Apply through a migration in the actual application.
-- Uses PostgreSQL dialect, gen_random_uuid() for UUID generation.

-- 1. users table
CREATE TABLE IF NOT EXISTS users (
    user_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username VARCHAR(100) NOT NULL,
    email VARCHAR(255) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'user'
        CHECK (role IN ('user', 'admin')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. projects table
CREATE TABLE IF NOT EXISTS projects (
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

-- 3. applications table
CREATE TABLE IF NOT EXISTS applications (
    application_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    application_name VARCHAR(150) NOT NULL,
    application_url TEXT NOT NULL,
    application_type VARCHAR(30) NOT NULL
        CHECK (application_type IN ('web', 'api', 'hybrid')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. requirements table
CREATE TABLE IF NOT EXISTS requirements (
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

-- 5. personas table
CREATE TABLE IF NOT EXISTS personas (
    persona_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id UUID NOT NULL REFERENCES projects(project_id) ON DELETE RESTRICT,
    persona_name VARCHAR(100) NOT NULL,
    user_role VARCHAR(50) NOT NULL,
    behaviour_description TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (project_id, persona_id)
);

-- 6. workflows table
CREATE TABLE IF NOT EXISTS workflows (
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

-- 7. persona_workflows table
CREATE TABLE IF NOT EXISTS persona_workflows (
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

-- 8. test_configurations table
CREATE TABLE IF NOT EXISTS test_configurations (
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

-- 9. test_runs table
CREATE TABLE IF NOT EXISTS test_runs (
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

-- 10. simulation_tasks table
CREATE TABLE IF NOT EXISTS simulation_tasks (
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

-- 11. test_results table
CREATE TABLE IF NOT EXISTS test_results (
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

-- 12. performance_metrics table
CREATE TABLE IF NOT EXISTS performance_metrics (
    metric_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    test_run_id UUID NOT NULL REFERENCES test_runs(test_run_id) ON DELETE RESTRICT,
    metric_name VARCHAR(100) NOT NULL,
    metric_value DOUBLE PRECISION NOT NULL,
    unit VARCHAR(30) NOT NULL,
    labels JSONB,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 13. defects table
CREATE TABLE IF NOT EXISTS defects (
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

-- 14. evidence table
CREATE TABLE IF NOT EXISTS evidence (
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

-- 15. agent_executions table
CREATE TABLE IF NOT EXISTS agent_executions (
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

-- 16. reports table
CREATE TABLE IF NOT EXISTS reports (
    report_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    test_run_id UUID NOT NULL REFERENCES test_runs(test_run_id) ON DELETE RESTRICT,
    report_type VARCHAR(30) NOT NULL
        CHECK (report_type IN ('html', 'pdf', 'json')),
    storage_path TEXT NOT NULL,
    generated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);