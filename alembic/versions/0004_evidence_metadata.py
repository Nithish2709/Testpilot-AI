"""0004 Evidence Metadata Persistence Columns

Revision ID: 0004_evidence_metadata
Revises: 0003_stage7_updates
Create Date: 2026-12-16 23:45:00.000000

Adds nullable metadata columns and duplicate-prevention constraint to the existing
`evidence` table for Phase 3.6 browser evidence persistence without creating extra tables
or inventing unsupported foreign-key relationships:
- step_id: workflow step identifier associated with capture
- file_size_bytes: verified artifact payload byte size (>= 0)
- captured_at: capture timestamp recorded by execution worker
- evidence_metadata: sanitized JSON metadata (step_name, workflow/task correlation, capture options)
- uq_evidence_run_storage_path: prevents duplicate metadata records per artifact path in a run
- idx_evidence_result_id: speeds up retrieval by test_results.result_id
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004_evidence_metadata"
down_revision: Union[str, None] = "0003_stage7_updates"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("evidence", schema=None) as batch_op:
        batch_op.add_column(sa.Column("step_id", sa.VARCHAR(length=100), nullable=True))
        batch_op.add_column(sa.Column("file_size_bytes", sa.INTEGER(), nullable=True))
        batch_op.add_column(sa.Column("captured_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(
            sa.Column(
                "evidence_metadata",
                sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
                nullable=True,
            )
        )
        batch_op.create_check_constraint(
            "ck_evidence_file_size_non_neg",
            "file_size_bytes IS NULL OR file_size_bytes >= 0",
        )
        batch_op.create_unique_constraint(
            "uq_evidence_run_storage_path",
            ["test_run_id", "storage_path"],
        )

    op.create_index("idx_evidence_result_id", "evidence", ["result_id"])


def downgrade() -> None:
    op.drop_index("idx_evidence_result_id", table_name="evidence")
    with op.batch_alter_table("evidence", schema=None) as batch_op:
        batch_op.drop_constraint("uq_evidence_run_storage_path", type_="unique")
        batch_op.drop_constraint("ck_evidence_file_size_non_neg", type_="check")
        batch_op.drop_column("evidence_metadata")
        batch_op.drop_column("captured_at")
        batch_op.drop_column("file_size_bytes")
        batch_op.drop_column("step_id")
