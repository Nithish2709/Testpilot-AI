"""DefectTestResult model — many-to-many junction correlating defects with test results."""

import uuid
from datetime import datetime
from sqlalchemy import UUID, DateTime, func, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class DefectTestResult(Base):
    """Many-to-many correlation between defects and failing test results."""

    __tablename__ = "defect_test_results"

    defect_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("defects.defect_id", ondelete="CASCADE"),
        primary_key=True,
    )
    result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("test_results.result_id", ondelete="CASCADE"),
        primary_key=True,
    )
    linked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
