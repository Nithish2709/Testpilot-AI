"""Persona model — simulated user types."""

import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class Persona(Base):
    """Simulated user types."""

    __tablename__ = "personas"

    persona_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.project_id", ondelete="RESTRICT"),
        nullable=False
    )
    persona_name: Mapped[str] = mapped_column(VARCHAR(100), nullable=False)
    user_role: Mapped[str] = mapped_column(VARCHAR(50), nullable=False)
    behaviour_description: Mapped[Optional[str]] = mapped_column(TEXT, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("project_id", "persona_id", name="uq_personas_project_persona"),
    )
