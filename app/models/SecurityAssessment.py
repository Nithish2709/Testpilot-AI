"""SecurityAssessment model — links a TestRun to an explicit TargetAuthorization (Phase 5.3)."""

from datetime import datetime
from typing import Any, Dict, List, Optional
import uuid
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    JSON,
    TEXT,
    UUID,
    UniqueConstraint,
    VARCHAR,
    func,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class SecurityAssessment(Base):
    """Lifecycle record for an authorized, scope-frozen security assessment."""

    __tablename__ = "security_assessments"

    assessment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT"),
        nullable=False,
    )
    authorization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("target_authorizations.authorization_id", ondelete="RESTRICT"),
        nullable=False,
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.project_id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.user_id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(VARCHAR(20), nullable=False, default="queued")
    enabled_categories: Mapped[List[str]] = mapped_column(
        JSON().with_variant(postgresql.JSONB(), "postgresql"),
        nullable=False,
    )
    config_snapshot: Mapped[Dict[str, Any]] = mapped_column(
        JSON().with_variant(postgresql.JSONB(), "postgresql"),
        nullable=False,
    )
    scope_snapshot: Mapped[Dict[str, Any]] = mapped_column(
        JSON().with_variant(postgresql.JSONB(), "postgresql"),
        nullable=False,
    )
    schema_version: Mapped[str] = mapped_column(VARCHAR(20), nullable=False, default="1.0")
    failure_category: Mapped[Optional[str]] = mapped_column(VARCHAR(80), nullable=True)
    failure_detail: Mapped[Optional[str]] = mapped_column(TEXT, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_security_assessments_status",
        ),
        UniqueConstraint("test_run_id", name="uq_security_assessments_test_run_id"),
        Index("idx_sec_assess_project_status", "project_id", "status"),
        Index("idx_sec_assess_auth_status", "authorization_id", "status"),
    )
