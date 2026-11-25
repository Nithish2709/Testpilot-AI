"""Persona model — simulated user types."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Persona(Base):
    """Simulated user types."""

    __tablename__ = "personas"

    persona_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    project_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("projects.project_id", ondelete="RESTRICT")
    )
    persona_name: Mapped[str] = mapped_column(
        sa_type=VARCHAR(100), nullable=False
    )
    user_role: Mapped[str] = mapped_column(
        sa_type=VARCHAR(50), nullable=False
    )
    behaviour_description: Mapped[str | None] = mapped_column(
        sa_type=TEXT, nullable=True
    )
    created_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )
    updated_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )

    __table_args__ = (
        {},
    )