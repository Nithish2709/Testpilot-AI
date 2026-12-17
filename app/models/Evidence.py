"""Evidence model — metadata and storage references for artifacts."""

import uuid
from datetime import datetime
from typing import Any, Dict, Optional
from sqlalchemy import UUID, VARCHAR, TEXT, INTEGER, DateTime, Index, JSON, func, CheckConstraint, ForeignKey, UniqueConstraint
from sqlalchemy.dialects import postgresql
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
    step_id: Mapped[Optional[str]] = mapped_column(VARCHAR(100), nullable=True)
    file_size_bytes: Mapped[Optional[int]] = mapped_column(INTEGER, nullable=True)
    captured_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    evidence_metadata: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("evidence_type IN ('screenshot', 'dom_snapshot', 'http_trace', 'log_excerpt', 'metrics_dump', 'other')", name="ck_evidence_type"),
        CheckConstraint("file_size_bytes IS NULL OR file_size_bytes >= 0", name="ck_evidence_file_size_non_neg"),
        UniqueConstraint("test_run_id", "storage_path", name="uq_evidence_run_storage_path"),
        Index("idx_evidence_test_run_id", "test_run_id"),
        Index("idx_evidence_result_id", "result_id"),
    )
