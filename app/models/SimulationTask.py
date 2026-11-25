"""SimulationTask model — persona/workflow execution assignment within a test run."""

from sqlalchemy import UUID, INTEGER, DateTime, String, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class SimulationTask(Base):
    """Represents an execution assignment: one persona performing one assigned workflow during a test run."""

    __tablename__ = "simulation_tasks"

    task_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT")
    )
    persona_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False
    )
    workflow_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False
    )
    virtual_user_number: Mapped = mapped_column(
        sa_type=INTEGER, nullable=True
    )
    execution_engine: Mapped[str] = mapped_column(
        sa_type=String(20), nullable=False
    )
    status: Mapped[str] = mapped_column(
        sa_type=VARCHAR(30), nullable=False, default="queued"
    )
    scheduled_at: Mapped = mapped_column(
        sa_type=DateTime(timezone=True), nullable=True
    )
    started_at: Mapped = mapped_column(
        sa_type=DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped = mapped_column(
        sa_type=DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )

    __table_args__ = (
        {},
    )