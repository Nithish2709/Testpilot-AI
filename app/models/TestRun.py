"""TestRun model — a single execution session using one saved configuration."""

import uuid
from datetime import datetime
from typing import Optional, Any
from sqlalchemy import UUID, VARCHAR, DateTime, func, CheckConstraint, ForeignKey, UniqueConstraint, JSON
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class TestRun(Base):
    """Represents one execution session using one saved configuration."""

    __tablename__ = "test_runs"

    test_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.project_id", ondelete="RESTRICT"),
        nullable=False
    )
    config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_configurations.config_id", ondelete="RESTRICT"),
        nullable=False
    )
    configuration_snapshot: Mapped[Any] = mapped_column(
        JSON, nullable=False,
        comment="Immutable frozen configuration parameters at time of test run execution"
    )
    status: Mapped[str] = mapped_column(VARCHAR(30), nullable=False, default="queued")
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name="ck_test_runs_status"),
        CheckConstraint("completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at", name="ck_test_runs_completed_after_started"),
        UniqueConstraint("project_id", "test_run_id", name="uq_test_runs_project_run"),
    )
