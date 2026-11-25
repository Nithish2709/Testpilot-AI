"""TestConfiguration model — reusable test settings."""

from sqlalchemy import UUID, VARCHAR, INTEGER, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class TestConfiguration(Base):
    """Reusable test settings."""

    __tablename__ = "test_configurations"

    config_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    project_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("projects.project_id", ondelete="RESTRICT")
    )
    config_name: Mapped[str] = mapped_column(
        sa_type=VARCHAR(120), nullable=False
    )
    virtual_users: Mapped[int] = mapped_column(
        sa_type=INTEGER, nullable=False
    )
    duration_seconds: Mapped[int] = mapped_column(
        sa_type=INTEGER, nullable=False
    )
    test_type: Mapped[str] = mapped_column(
        sa_type=VARCHAR(30), nullable=False
    )
    ramp_up_seconds: Mapped[int] = mapped_column(
        sa_type=INTEGER, nullable=False, server_default=0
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