"""0009 Security Assessments Table

Revision ID: 0009_security_assessments
Revises: 0008_target_authorizations
Create Date: 2026-12-24 06:40:00.000000

Creates `security_assessments` linking a standard `test_runs` row (1:1) to an explicit
`target_authorizations` row with frozen config & scope snapshots (Phase 5.3).
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0009_security_assessments"
down_revision: Union[str, None] = "0008_target_authorizations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "security_assessments",
        sa.Column(
            "assessment_id",
            sa.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "test_run_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("test_runs.test_run_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "authorization_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("target_authorizations.authorization_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("projects.project_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_by",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.user_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("status", sa.VARCHAR(length=20), nullable=False, server_default="queued"),
        sa.Column(
            "enabled_categories",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "config_snapshot",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "scope_snapshot",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column("schema_version", sa.VARCHAR(length=20), nullable=False, server_default="1.0"),
        sa.Column("failure_category", sa.VARCHAR(length=80), nullable=True),
        sa.Column("failure_detail", sa.TEXT(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_security_assessments_status",
        ),
        sa.UniqueConstraint("test_run_id", name="uq_security_assessments_test_run_id"),
    )
    op.create_index("idx_sec_assess_project_status", "security_assessments", ["project_id", "status"])
    op.create_index("idx_sec_assess_auth_status", "security_assessments", ["authorization_id", "status"])


def downgrade() -> None:
    op.drop_index("idx_sec_assess_auth_status", table_name="security_assessments")
    op.drop_index("idx_sec_assess_project_status", table_name="security_assessments")
    op.drop_table("security_assessments")
