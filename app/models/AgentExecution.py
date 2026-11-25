"""AgentExecution model — tracks AI agent activity at project-analysis time or during a test run."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AgentExecution(Base):
    """Tracks AI agent activity at project-analysis time or during a test run."""

    __tablename__ = "agent_executions"

    agent_execution_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    project_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("projects.project_id", ondelete="RESTRICT")
    )
    test_run_id = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=True,
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT")
    )
    agent_name = mapped_column(sa_type=VARCHAR(100), nullable=False)
    status = mapped_column(sa_type=VARCHAR(30), nullable=False, default="queued")
    input_data = mapped_column()
    output_data = mapped_column()
    error_message = mapped_column(sa_type=TEXT, nullable=True)
    started_at = mapped_column(sa_type=DateTime(timezone=True), nullable=True)
    completed_at = mapped_column(sa_type=DateTime(timezone=True), nullable=True)
    created_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )

    __table_args__ = (
        {},
    )