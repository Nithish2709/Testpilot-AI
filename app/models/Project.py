"""Project model — a user's testing workspace."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Project(Base):
    """A user's testing workspace."""

    __tablename__ = "projects"

    project_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    user_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("users.user_id", ondelete="RESTRICT")
    )
    project_name: Mapped[str] = mapped_column(
        sa_type=VARCHAR(150), nullable=False
    )
    description: Mapped[str | None] = mapped_column(
        sa_type=TEXT, nullable=True
    )
    status: Mapped[str] = mapped_column(
        sa_type=VARCHAR(30), nullable=False, default="active"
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
            "status IN ('active', 'archived', 'disabled')",
            name="ck_projects_status"
        ),
    )