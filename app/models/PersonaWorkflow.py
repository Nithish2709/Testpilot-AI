"""PersonaWorkflow junction table — M:N assignment of workflows to personas."""

import uuid
from datetime import datetime
from sqlalchemy import UUID, DateTime, func, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class PersonaWorkflow(Base):
    """Junction table for Persona–Workflow many-to-many relationship."""

    __tablename__ = "persona_workflows"

    persona_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("personas.persona_id", ondelete="RESTRICT"),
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
        UniqueConstraint("project_id", "persona_id", "workflow_id", name="uq_persona_workflows_project_pair"),
    )
