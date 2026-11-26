"""SimulationTask model — persona/workflow execution assignment within a test run."""

import uuid
from datetime import datetime
from typing import Optional, Any
from sqlalchemy import UUID, INTEGER, DateTime, VARCHAR, func, CheckConstraint, ForeignKey, JSON
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class SimulationTask(Base):
    """Represents an execution assignment: one persona performing one assigned workflow during a test run."""

    __tablename__ = "simulation_tasks"

    task_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT"),
        nullable=False
    )
    persona_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    workflow_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    workflow_snapshot: Mapped[Any] = mapped_column(
        JSON, nullable=False,
        comment="Immutable snapshot of workflow steps and invariants at execution time"
    )
    virtual_user_number: Mapped[Optional[int]] = mapped_column(INTEGER, nullable=True)
    execution_engine: Mapped[str] = mapped_column(VARCHAR(20), nullable=False)
    status: Mapped[str] = mapped_column(VARCHAR(30), nullable=False, default="queued")
    scheduled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("execution_engine IN ('locust', 'playwright', 'other')", name="ck_simulation_tasks_engine"),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'cancelled')", name="ck_simulation_tasks_status"),
        CheckConstraint("virtual_user_number IS NULL OR virtual_user_number > 0", name="ck_simulation_tasks_vu_num"),
        CheckConstraint("completed_at IS NULL OR started_at IS NULL OR completed_at >= started_at", name="ck_simulation_tasks_completed_after_started"),
    )
