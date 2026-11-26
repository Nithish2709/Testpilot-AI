"""Defect model — issues identified during a test run."""

import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class Defect(Base):
    """Stores issues identified by automated checks or analysis."""

    __tablename__ = "defects"

    defect_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT"),
        nullable=False
    )
    result_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_results.result_id", ondelete="RESTRICT"),
        nullable=True
    )
    title: Mapped[str] = mapped_column(VARCHAR(200), nullable=False)
    description: Mapped[str] = mapped_column(TEXT, nullable=False)
    severity: Mapped[str] = mapped_column(VARCHAR(20), nullable=False)
    status: Mapped[str] = mapped_column(VARCHAR(20), nullable=False, default="open")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("severity IN ('low', 'medium', 'high', 'critical')", name="ck_defects_severity"),
        CheckConstraint("status IN ('open', 'triaged', 'resolved', 'closed', 'wontfix')", name="ck_defects_status"),
    )
