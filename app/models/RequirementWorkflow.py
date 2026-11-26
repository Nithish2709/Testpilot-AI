"""RequirementWorkflow junction table — M:N traceability between requirements and workflows."""

import uuid
from datetime import datetime
from sqlalchemy import UUID, DateTime, func, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class RequirementWorkflow(Base):
    """Junction table mapping requirements to validating workflows."""

    __tablename__ = "requirement_workflows"

    requirement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("requirements.requirement_id", ondelete="RESTRICT"),
        primary_key=True
    )
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workflows.workflow_id", ondelete="RESTRICT"),
        primary_key=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.project_id", ondelete="RESTRICT"),
        nullable=False
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "project_id", "requirement_id", "workflow_id",
            name="uq_requirement_workflows_project_pair"
        ),
    )
