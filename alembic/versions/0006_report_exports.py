"""0006 Report Exports Table

Revision ID: 0006_report_exports
Revises: 0005_report_intelligence
Create Date: 2026-12-21 17:20:00.000000

Creates the `report_exports` table storing private PDF/HTML document export metadata
associated with persisted `reports` rows (Phase 4.13).
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0006_report_exports"
down_revision: Union[str, None] = "0005_report_intelligence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "report_exports",
        sa.Column(
            "export_id",
            sa.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "report_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("reports.report_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("export_format", sa.VARCHAR(length=10), nullable=False),
        sa.Column("storage_path", sa.TEXT(), nullable=True),
        sa.Column("mime_type", sa.VARCHAR(length=100), nullable=True),
        sa.Column("file_size_bytes", sa.INTEGER(), nullable=True),
        sa.Column("status", sa.VARCHAR(length=20), nullable=False, server_default="queued"),
        sa.Column("error_category", sa.VARCHAR(length=80), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("export_format IN ('pdf', 'html')", name="ck_report_exports_format"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed')",
            name="ck_report_exports_status",
        ),
        sa.CheckConstraint(
            "file_size_bytes IS NULL OR file_size_bytes >= 0",
            name="ck_report_exports_file_size_non_neg",
        ),
        sa.UniqueConstraint("report_id", "export_format", name="uq_report_exports_report_format"),
    )
    op.create_index("idx_report_exports_report_id", "report_exports", ["report_id"])


def downgrade() -> None:
    op.drop_index("idx_report_exports_report_id", table_name="report_exports")
    op.drop_table("report_exports")
