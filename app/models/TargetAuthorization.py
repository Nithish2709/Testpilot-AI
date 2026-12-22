"""TargetAuthorization model — explicit, scope-bound gate for security assessments (Phase 5.2)."""

from datetime import datetime
from typing import List, Optional
import uuid
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    INTEGER,
    Index,
    JSON,
    TEXT,
    UUID,
    VARCHAR,
    func,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class TargetAuthorization(Base):
    """Explicit authorization record required before any security assessment may execute."""

    __tablename__ = "target_authorizations"

    authorization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.project_id", ondelete="RESTRICT"),
        nullable=False,
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("applications.application_id", ondelete="RESTRICT"),
        nullable=False,
    )
    approved_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.user_id", ondelete="RESTRICT"),
        nullable=False,
    )
    environment: Mapped[str] = mapped_column(VARCHAR(20), nullable=False, default="staging")
    allowed_domains: Mapped[List[str]] = mapped_column(
        JSON().with_variant(postgresql.JSONB(), "postgresql"),
        nullable=False,
    )
    allowed_ports: Mapped[List[int]] = mapped_column(
        JSON().with_variant(postgresql.JSONB(), "postgresql"),
        nullable=False,
    )
    allowed_path_prefixes: Mapped[List[str]] = mapped_column(
        JSON().with_variant(postgresql.JSONB(), "postgresql"),
        nullable=False,
    )
    max_rps: Mapped[int] = mapped_column(INTEGER, nullable=False, default=5)
    max_concurrency: Mapped[int] = mapped_column(INTEGER, nullable=False, default=2)
    allow_destructive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(VARCHAR(20), nullable=False, default="active")
    authorization_note: Mapped[Optional[str]] = mapped_column(TEXT, nullable=True)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.user_id", ondelete="SET NULL"),
        nullable=True,
    )
    revocation_reason: Mapped[Optional[str]] = mapped_column(TEXT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "environment IN ('dev', 'sandbox', 'staging', 'production')",
            name="ck_target_auth_environment",
        ),
        CheckConstraint(
            "status IN ('active', 'revoked', 'expired')",
            name="ck_target_auth_status",
        ),
        CheckConstraint("max_rps BETWEEN 1 AND 50", name="ck_target_auth_max_rps"),
        CheckConstraint("max_concurrency BETWEEN 1 AND 10", name="ck_target_auth_max_concurrency"),
        CheckConstraint("valid_until > valid_from", name="ck_target_auth_validity_window"),
        Index("idx_target_auth_project_status", "project_id", "status"),
        Index("idx_target_auth_app_status_until", "application_id", "status", "valid_until"),
    )
