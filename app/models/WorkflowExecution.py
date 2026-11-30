"""WorkflowExecution model — concrete execution record of a specific workflow version."""

import uuid
from datetime import datetime
from typing import Optional, Any
from sqlalchemy import UUID, VARCHAR, INTEGER, DateTime, func, CheckConstraint, ForeignKey, JSON
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class WorkflowExecution(Base):
    """Execution record referencing the exact immutable workflow version executed."""

    __tablename__ = "workflow_executions"

    execution_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_runs.test_run_id", ondelete="CASCADE"),
        nullable=False,
    )
    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workflow_versions.version_id", ondelete="RESTRICT"),
        nullable=False,
    )
    persona_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("personas.persona_id", ondelete="SET NULL"),
        nullable=True,
    )
    virtual_user_index: Mapped[Optional[int]] = mapped_column(INTEGER, nullable=True)
    engine_type: Mapped[str] = mapped_column(VARCHAR(20), nullable=False, default="locust")
    status: Mapped[str] = mapped_column(VARCHAR(30), nullable=False, default="queued")
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    execution_log: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("engine_type IN ('locust', 'playwright', 'hybrid', 'other')", name="ck_workflow_exec_engine"),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name="ck_workflow_exec_status"),
    )
