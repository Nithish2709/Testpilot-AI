"""Report model — generated report metadata."""

import uuid
from datetime import datetime
from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class Report(Base):
    """Stores generated report metadata."""

    __tablename__ = "reports"

    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT"),
        nullable=False
    )
    report_type: Mapped[str] = mapped_column(VARCHAR(30), nullable=False)
    storage_path: Mapped[str] = mapped_column(TEXT, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("report_type IN ('html', 'pdf', 'json', 'summary')", name="ck_reports_type"),
    )
