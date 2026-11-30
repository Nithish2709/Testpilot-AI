"""TestResult model — functional checks or task-level outcomes."""

import uuid
from datetime import datetime
from typing import Optional, Any
from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint, ForeignKey, UniqueConstraint, JSON
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class TestResult(Base):
    """Stores functional checks or task-level outcomes."""

    __tablename__ = "test_results"

    result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT"),
        nullable=False
    )
    task_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("simulation_tasks.task_id", ondelete="RESTRICT"),
        nullable=True
    )
    execution_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workflow_executions.execution_id", ondelete="SET NULL"),
        nullable=True
    )
    test_name: Mapped[str] = mapped_column(VARCHAR(150), nullable=False)
    status: Mapped[str] = mapped_column(VARCHAR(20), nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(TEXT, nullable=True)
    expected_value: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    actual_value: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("status IN ('passed', 'failed', 'skipped', 'error')", name="ck_test_results_status"),
        UniqueConstraint("test_run_id", "result_id", name="uq_test_results_run_result"),
    )
