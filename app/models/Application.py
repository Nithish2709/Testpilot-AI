"""Application model — target application details. URL stored here only."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Application(Base):
    """Target application registered inside a project."""

    __tablename__ = "applications"

    application_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    project_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("projects.project_id", ondelete="RESTRICT")
    )
    application_name: Mapped[str] = mapped_column(
        sa_type=VARCHAR(150), nullable=False
    )
    application_url: Mapped[str] = mapped_column(
        sa_type=TEXT, nullable=False
    )
    application_type: Mapped[str] = mapped_column(
        sa_type=VARCHAR(30), nullable=False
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
            "application_type IN ('web', 'api', 'hybrid')",
            name="ck_applications_type"
        ),
    )