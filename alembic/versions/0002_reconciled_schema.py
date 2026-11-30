"""0002 Reconciled Schema Migration

Revision ID: 0002_reconciled_schema
Revises: 0001_initial_schema
Create Date: 2026-11-30 09:50:00.000000

Reconciles schema with Architecture Decisions:
1. TargetApplication 1:N Projects (projects.application_id FK, applications.owner_id FK)
2. Workflow versioning (workflow_versions and workflow_executions tables)
3. Defect ↔ TestResult M:N correlation (defect_test_results table)
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_reconciled_schema"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Update applications: add owner_id, drop legacy project_id
    op.execute("DROP INDEX IF EXISTS idx_applications_project_id")
    op.execute("ALTER TABLE applications DROP CONSTRAINT IF EXISTS applications_project_id_fkey CASCADE")
    op.execute("ALTER TABLE applications DROP COLUMN IF EXISTS project_id CASCADE")
    op.execute("ALTER TABLE applications ADD COLUMN IF NOT EXISTS owner_id UUID REFERENCES users(user_id) ON DELETE RESTRICT")
    op.execute("CREATE INDEX IF NOT EXISTS idx_applications_owner_id ON applications(owner_id)")

    # 2. Update projects: add application_id FK pointing to applications
    op.execute("ALTER TABLE projects ADD COLUMN IF NOT EXISTS application_id UUID REFERENCES applications(application_id) ON DELETE RESTRICT")
    op.execute("CREATE INDEX IF NOT EXISTS idx_projects_application_id ON projects(application_id)")

    # 3. Create workflow_versions table
    op.create_table(
        "workflow_versions",
        sa.Column("version_id", sa.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workflow_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("steps", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("changelog", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["workflow_id"], ["workflows.workflow_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("version_id"),
        sa.UniqueConstraint("workflow_id", "version_number", name="uq_workflow_versions_wf_ver"),
    )

    # 4. Create workflow_executions table
    op.create_table(
        "workflow_executions",
        sa.Column("execution_id", sa.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("test_run_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("version_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("persona_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("virtual_user_index", sa.Integer(), nullable=True),
        sa.Column("engine_type", sa.String(length=20), nullable=False, server_default="locust"),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="queued"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("execution_log", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("engine_type IN ('locust', 'playwright', 'hybrid', 'other')", name="ck_workflow_exec_engine"),
        sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name="ck_workflow_exec_status"),
        sa.ForeignKeyConstraint(["test_run_id"], ["test_runs.test_run_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["version_id"], ["workflow_versions.version_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["persona_id"], ["personas.persona_id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("execution_id"),
    )

    # 5. Create defect_test_results table (M:N junction)
    op.create_table(
        "defect_test_results",
        sa.Column("defect_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("result_id", sa.UUID(as_uuid=True), nullable=False),
        sa.Column("linked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["defect_id"], ["defects.defect_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["result_id"], ["test_results.result_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("defect_id", "result_id"),
    )

    # 6. Update test_results: add execution_id FK pointing to workflow_executions
    op.execute("ALTER TABLE test_results ADD COLUMN IF NOT EXISTS execution_id UUID REFERENCES workflow_executions(execution_id) ON DELETE SET NULL")


def downgrade() -> None:
    with op.batch_alter_table("test_results", schema=None) as batch_op:
        batch_op.drop_constraint("fk_test_results_execution_id", type_="foreignkey")
        batch_op.drop_column("execution_id")

    op.drop_table("defect_test_results")
    op.drop_table("workflow_executions")
    op.drop_table("workflow_versions")

    with op.batch_alter_table("projects", schema=None) as batch_op:
        batch_op.drop_constraint("fk_projects_application_id", type_="foreignkey")
        batch_op.drop_column("application_id")

    with op.batch_alter_table("applications", schema=None) as batch_op:
        batch_op.drop_constraint("fk_applications_owner_id", type_="foreignkey")
        batch_op.drop_column("owner_id")
