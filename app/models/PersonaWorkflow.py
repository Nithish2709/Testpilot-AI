"""PersonaWorkflow junction table — M:N assignment of workflows to personas."""

from sqlalchemy import UUID, DateTime, func, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class PersonaWorkflow(Base):
    """Junction table for Persona–Workflow many-to-many relationship."""

    __tablename__ = "persona_workflows"

    persona_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("personas.persona_id", ondelete="RESTRICT")
    )
    workflow_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("workflows.workflow_id", ondelete="RESTRICT")
    )
    project_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("projects.project_id", ondelete="RESTRICT")
    )
    assigned_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )

    __table_args__ = (
        {},
    )