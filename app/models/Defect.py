"""Defect model — issues identified during a test run."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Defect(Base):
    """Stores issues identified by automated checks or analysis."""

    __tablename__ = "defects"

    defect_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT")
    )
    result_id = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=True,
        ForeignKey("test_results.test_run_id", ondelete="RESTRICT")
    )
    title: Mapped[str] = mapped_column(sa_type=VARCHAR(200), nullable=False)
    description: Mapped[str] = mapped_column(sa_type=TEXT, nullable=False)
    severity = mapped_column(sa_type=VARCHAR(20), nullable=False)
    status = mapped_column(sa_type=VARCHAR(20), nullable=False, default="open")
    created_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )
    updated_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )

    __table_args__ = (
        {},
    )