"""PerformanceMetric model — time-series performance measurements."""

from sqlalchemy import UUID, VARCHAR, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class PerformanceMetric(Base):
    """Stores sampled performance measurements."""

    __tablename__ = "performance_metrics"

    metric_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT")
    )
    metric_name: Mapped[str] = mapped_column(
        sa_type=VARCHAR(100), nullable=False
    )
    metric_value = mapped_column()
    unit: Mapped[str] = mapped_column(sa_type=VARCHAR(30), nullable=False)
    labels = mapped_column()
    recorded_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )

    __table_args__ = (
        {},
    )