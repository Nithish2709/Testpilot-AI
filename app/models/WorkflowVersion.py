"""WorkflowVersion model — immutable versioned definitions of workflow steps."""

import uuid
from datetime import datetime
from typing import Optional, Any
from sqlalchemy import UUID, VARCHAR, INTEGER, TEXT, DateTime, func, ForeignKey, UniqueConstraint, JSON
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class WorkflowVersion(Base):
    """Immutable versioned definition of a workflow's steps and parameters."""

    __tablename__ = "workflow_versions"

    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workflows.workflow_id", ondelete="CASCADE"),
        nullable=False,
    )
    version_number: Mapped[int] = mapped_column(INTEGER, nullable=False, default=1)
    steps: Mapped[Any] = mapped_column(
        JSON, nullable=False, comment="Immutable sequence of steps and assertions for this version"
    )
    changelog: Mapped[Optional[str]] = mapped_column(TEXT, nullable=True)
    status: Mapped[str] = mapped_column(VARCHAR(30), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workflow_id", "version_number", name="uq_workflow_versions_wf_ver"),
    )
