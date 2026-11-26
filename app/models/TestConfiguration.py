"""TestConfiguration model — reusable test settings."""

import uuid
from datetime import datetime
from sqlalchemy import UUID, VARCHAR, INTEGER, DateTime, func, CheckConstraint, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class TestConfiguration(Base):
    """Reusable test settings."""

    __tablename__ = "test_configurations"

    config_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.project_id", ondelete="RESTRICT"),
        nullable=False
    )
    config_name: Mapped[str] = mapped_column(VARCHAR(120), nullable=False)
    virtual_users: Mapped[int] = mapped_column(INTEGER, nullable=False)
    duration_seconds: Mapped[int] = mapped_column(INTEGER, nullable=False)
    test_type: Mapped[str] = mapped_column(VARCHAR(30), nullable=False)
    ramp_up_seconds: Mapped[int] = mapped_column(INTEGER, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("virtual_users BETWEEN 10 AND 500", name="ck_test_configurations_virtual_users"),
        CheckConstraint("duration_seconds > 0", name="ck_test_configurations_duration_seconds"),
        CheckConstraint("test_type IN ('functional', 'load', 'stress', 'spike', 'soak', 'combined')", name="ck_test_configurations_test_type"),
        CheckConstraint("ramp_up_seconds >= 0", name="ck_test_configurations_ramp_up_seconds"),
        UniqueConstraint("project_id", "config_id", name="uq_test_configurations_project_config"),
    )
