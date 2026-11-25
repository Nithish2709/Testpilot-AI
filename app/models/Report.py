"""Report model — generated report metadata."""

from sqlalchemy import UUID, VARCHAR, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Report(Base):
    """Stores generated report metadata."""

    __tablename__ = "reports"

    report_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT")
    )
    report_type = mapped_column(sa_type=VARCHAR(30), nullable=False)
    storage_path = mapped_column(sa_type=TEXT, nullable=False)
    generated_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )

    __table_args__ = (
        {},
    )