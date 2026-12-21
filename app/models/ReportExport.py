"""ReportExport model — durable metadata for exported PDF/HTML report documents (Phase 4.13)."""

from datetime import datetime
from typing import Optional
import uuid
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    INTEGER,
    Index,
    TEXT,
    UUID,
    UniqueConstraint,
    VARCHAR,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class ReportExport(Base):
    """Tracks generated PDF/HTML document exports associated with a Report."""

    __tablename__ = "report_exports"

    export_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("reports.report_id", ondelete="CASCADE"),
        nullable=False,
    )
    export_format: Mapped[str] = mapped_column(VARCHAR(10), nullable=False)
    storage_path: Mapped[Optional[str]] = mapped_column(TEXT, nullable=True)
    mime_type: Mapped[Optional[str]] = mapped_column(VARCHAR(100), nullable=True)
    file_size_bytes: Mapped[Optional[int]] = mapped_column(INTEGER, nullable=True)
    status: Mapped[str] = mapped_column(VARCHAR(20), nullable=False, default="queued")
    error_category: Mapped[Optional[str]] = mapped_column(VARCHAR(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("export_format IN ('pdf', 'html')", name="ck_report_exports_format"),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'expired', 'deleted')",
            name="ck_report_exports_status",
        ),
        CheckConstraint(
            "file_size_bytes IS NULL OR file_size_bytes >= 0",
            name="ck_report_exports_file_size_non_neg",
        ),
        UniqueConstraint("report_id", "export_format", name="uq_report_exports_report_format"),
        Index("idx_report_exports_report_id", "report_id"),
    )
