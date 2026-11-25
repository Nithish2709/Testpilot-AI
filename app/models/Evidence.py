"""Evidence model — metadata and storage references for artifacts."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class Evidence(Base):
    """Stores metadata and storage references for artifacts."""

    __tablename__ = "evidence"

    evidence_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    test_run_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=False,
        ForeignKey("test_runs.test_run_id", ondelete="RESTRICT")
    )
    result_id = mapped_column(
        sa_type=UUID(as_uuid=False), nullable=True,
        ForeignKey("test_results.test_run_id", ondelete="RESTRICT")
    )
    evidence_type = mapped_column(sa_type=VARCHAR(30), nullable=False)
    storage_path = mapped_column(sa_type=TEXT, nullable=False)
    content_type = mapped_column(sa_type=VARCHAR(120), nullable=True)
    created_at: Mapped[DateTime] = mapped_column(
        sa_type=DateTime(timezone=True), nullable=False,
        server_default=func.now()
    )

    __table_args__ = (
        {},
    )