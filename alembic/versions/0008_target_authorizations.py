"""0008 Target Authorizations Table

Revision ID: 0008_target_authorizations
Revises: 0007_report_export_lifecycle
Create Date: 2026-12-22 06:15:00.000000

Creates `target_authorizations` table enforcing explicit, scope-bound, unexpired
authorization prior to any security assessment (Phase 5.2).
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0008_target_authorizations"
down_revision: Union[str, None] = "0007_report_export_lifecycle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "target_authorizations",
        sa.Column(
            "authorization_id",
            sa.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "project_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("projects.project_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "application_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("applications.application_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "approved_by",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.user_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("environment", sa.VARCHAR(length=20), nullable=False, server_default="staging"),
        sa.Column(
            "allowed_domains",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "allowed_ports",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "allowed_path_prefixes",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column("max_rps", sa.INTEGER(), nullable=False, server_default="5"),
        sa.Column("max_concurrency", sa.INTEGER(), nullable=False, server_default="2"),
        sa.Column("allow_destructive", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("status", sa.VARCHAR(length=20), nullable=False, server_default="active"),
        sa.Column("authorization_note", sa.TEXT(), nullable=True),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "revoked_by",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.user_id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("revocation_reason", sa.TEXT(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "environment IN ('dev', 'sandbox', 'staging', 'production')",
            name="ck_target_auth_environment",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'revoked', 'expired')",
            name="ck_target_auth_status",
        ),
        sa.CheckConstraint("max_rps BETWEEN 1 AND 50", name="ck_target_auth_max_rps"),
        sa.CheckConstraint("max_concurrency BETWEEN 1 AND 10", name="ck_target_auth_max_concurrency"),
        sa.CheckConstraint("valid_until > valid_from", name="ck_target_auth_validity_window"),
    )
    op.create_index("idx_target_auth_project_status", "target_authorizations", ["project_id", "status"])
    op.create_index(
        "idx_target_auth_app_status_until",
        "target_authorizations",
        ["application_id", "status", "valid_until"],
    )


def downgrade() -> None:
    op.drop_index("idx_target_auth_app_status_until", table_name="target_authorizations")
    op.drop_index("idx_target_auth_project_status", table_name="target_authorizations")
    op.drop_table("target_authorizations")
