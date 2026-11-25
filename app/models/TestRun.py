"""TestRun model — a single execution session using one saved configuration."""

from sqlalchemy import UUID, VARCHAR, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class TestRun(Base):
    """Represents one execution session using one saved configuration."""

    __tablename__ = "test_runs"

    test_run_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    project_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("projects.project_id", ondelete="RESTRICT")
    )
    config_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("test_configurations.project_id_config_id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(
        sa_type=VARCHAR(30), nullable=False, default="queued"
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