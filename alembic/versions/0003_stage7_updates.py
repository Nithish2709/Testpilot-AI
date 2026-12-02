"""0003 Stage 7 Constraints Alignment

Revision ID: 0003_stage7_updates
Revises: 0002_reconciled_schema
Create Date: 2026-12-02 10:30:00.000000

Aligns database check constraints with Stage 7 API Design & RBAC:
1. users.role supports 'developer', 'admin', 'viewer', and legacy 'user'.
2. test_configurations.virtual_users allows 1..500 virtual users.
"""

from typing import Sequence, Union
from alembic import op

revision: str = "0003_stage7_updates"
down_revision: Union[str, None] = "0002_reconciled_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_role")
    op.execute(
        "ALTER TABLE users ADD CONSTRAINT ck_users_role CHECK (role IN ('developer', 'admin', 'viewer', 'user'))"
    )
    op.execute("ALTER TABLE users ALTER COLUMN role SET DEFAULT 'developer'")

    op.execute("ALTER TABLE test_configurations DROP CONSTRAINT IF EXISTS ck_test_configurations_virtual_users")
    op.execute(
        "ALTER TABLE test_configurations ADD CONSTRAINT ck_test_configurations_virtual_users CHECK (virtual_users BETWEEN 1 AND 500)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE test_configurations DROP CONSTRAINT IF EXISTS ck_test_configurations_virtual_users")
    op.execute(
        "ALTER TABLE test_configurations ADD CONSTRAINT ck_test_configurations_virtual_users CHECK (virtual_users BETWEEN 10 AND 500)"
    )

    op.execute("ALTER TABLE users ALTER COLUMN role SET DEFAULT 'user'")
    op.execute("ALTER TABLE users DROP CONSTRAINT IF EXISTS ck_users_role")
    op.execute(
        "ALTER TABLE users ADD CONSTRAINT ck_users_role CHECK (role IN ('user', 'admin'))"
    )
