"""TestResult model — functional checks or task-level outcomes."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class TestResult(Base):
    """Stores functional checks or task-level outcomes."""

    __tablename__ = "test_results"

    result_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT")
    )
    task_id: Mapped = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=True,
        ForeignKey("simulation_tasks.task_id", ondelete="RESTRICT")
    )
    test_name: Mapped[str] = mapped_column(
        sa_type=VARCHAR(150), nullable=False
    )
    status: Mapped[str] = mapped_column(
        sa_type=VARCHAR(20), nullable=False
    )
    error_message: Mapped = mapped_column(
        sa_type=TEXT, nullable=True
    )
    expected_value = mapped_column(sa_type=JSON, nullable=True)
    actual_value = mapped_column(sa_type=JSON, nullable=True)
    executed_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )

    __table_args__ = (
        {},
    )