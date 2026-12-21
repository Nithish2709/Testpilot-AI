"""0007 Report Export Lifecycle States

Revision ID: 0007_report_export_lifecycle
Revises: 0006_report_exports
Create Date: 2026-12-21 17:30:00.000000

Extends `report_exports` with `expired_at` timestamp and allows `expired` / `deleted`
lifecycle states in `ck_report_exports_status` (Phase 4.14).
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0007_report_export_lifecycle"
down_revision: Union[str, None] = "0006_report_exports"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("report_exports", schema=None) as batch_op:
        batch_op.add_column(sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.drop_constraint("ck_report_exports_status", type_="check")
        batch_op.create_check_constraint(
            "ck_report_exports_status",
            "status IN ('queued', 'running', 'completed', 'failed', 'expired', 'deleted')",
        )


def downgrade() -> None:
    with op.batch_alter_table("report_exports", schema=None) as batch_op:
        batch_op.drop_constraint("ck_report_exports_status", type_="check")
        batch_op.create_check_constraint(
            "ck_report_exports_status",
            "status IN ('queued', 'running', 'completed', 'failed')",
        )
        batch_op.drop_column("expired_at")
