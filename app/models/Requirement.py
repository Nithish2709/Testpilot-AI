"""Requirement model — features and expected behaviour."""

import uuid
from datetime import datetime
from typing import Optional
from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class Requirement(Base):
    """Features and expected behaviour supplied by the project owner or derived during analysis."""

    __tablename__ = "requirements"

    requirement_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.project_id", ondelete="RESTRICT"),
        nullable=False
    )
    title: Mapped[str] = mapped_column(VARCHAR(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(TEXT, nullable=True)
    expected_behaviour: Mapped[str] = mapped_column(TEXT, nullable=False)
    priority: Mapped[str] = mapped_column(VARCHAR(20), nullable=False, default="medium")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("priority IN ('low', 'medium', 'high', 'critical')", name="ck_requirements_priority"),
    )
