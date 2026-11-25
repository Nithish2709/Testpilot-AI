"""Requirement model — features and expected behaviour."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Requirement(Base):
    """Features and expected behaviour supplied by the project owner or derived during analysis."""

    __tablename__ = "requirements"

    requirement_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    project_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("projects.project_id", ondelete="RESTRICT")
    )
    title: Mapped[str] = mapped_column(
        sa_type=VARCHAR(200), nullable=False
    )
    description: Mapped[str | None] = mapped_column(
        sa_type=TEXT, nullable=True
    )
    expected_behaviour: Mapped[str] = mapped_column(
        sa_type=TEXT, nullable=False
    )
    priority: Mapped[str] = mapped_column(
        sa_type=VARCHAR(20), nullable=False, default="medium"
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
        CheckConstraint(
            "priority IN ('low', 'medium', 'high', 'critical')",
            name="ck_requirements_priority"
        ),
    )