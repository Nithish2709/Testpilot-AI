"""Workflow model — reusable user action sequences. Steps stored as JSONB."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import JSON as SA_JSON

from .base import Base


class Workflow(Base):
    """Reusable user action sequences."""

    __tablename__ = "workflows"

    workflow_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    project_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("projects.project_id", ondelete="RESTRICT")
    )
    workflow_name: Mapped[str] = mapped_column(
        sa_type=VARCHAR(150), nullable=False
    )
    description: Mapped[str | None] = mapped_column(
        sa_type=TEXT, nullable=True
    )
    steps: Mapped = mapped_column(sa_type=SA_JSON, nullable=False)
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