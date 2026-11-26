"""Evidence model — metadata and storage references for artifacts."""

import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class Evidence(Base):
    """Stores metadata and storage references for artifacts (screenshots, traces, logs)."""

    __tablename__ = "evidence"

    evidence_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT"),
        nullable=False
    )
    result_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_results.result_id", ondelete="SET NULL"),
        nullable=True
    )
    defect_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("defects.defect_id", ondelete="SET NULL"),
        nullable=True
    )
    evidence_type: Mapped[str] = mapped_column(VARCHAR(30), nullable=False)
    storage_path: Mapped[str] = mapped_column(TEXT, nullable=False)
    content_type: Mapped[Optional[str]] = mapped_column(VARCHAR(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("evidence_type IN ('screenshot', 'dom_snapshot', 'http_trace', 'log_excerpt', 'metrics_dump', 'other')", name="ck_evidence_type"),
    )
