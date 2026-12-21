"""0005 Persistent Report Intelligence Snapshot Columns

Revision ID: 0005_report_intelligence
Revises: 0004_evidence_metadata
Create Date: 2026-12-21 17:10:00.000000

Adds nullable database-backed intelligence snapshot columns and duplicate-prevention
constraint to the existing `reports` table for Phase 4.12 without altering existing rows:
- intelligence_snapshot: validated JSON/JSONB ReportIntelligenceOut snapshot
- intelligence_schema_version: snapshot schema version string (e.g. "1.0")
- intelligence_generated_at: UTC timestamp when the snapshot was generated
- uq_reports_run_storage_path: prevents duplicate report rows per storage path on retry
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0005_report_intelligence"
down_revision: Union[str, None] = "0004_evidence_metadata"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("reports", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "intelligence_snapshot",
                sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column("intelligence_schema_version", sa.VARCHAR(length=20), nullable=True)
        )
        batch_op.add_column(
            sa.Column("intelligence_generated_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.create_unique_constraint(
            "uq_reports_run_storage_path",
            ["test_run_id", "storage_path"],
        )


def downgrade() -> None:
    with op.batch_alter_table("reports", schema=None) as batch_op:
        batch_op.drop_constraint("uq_reports_run_storage_path", type_="unique")
        batch_op.drop_column("intelligence_generated_at")
        batch_op.drop_column("intelligence_schema_version")
        batch_op.drop_column("intelligence_snapshot")
