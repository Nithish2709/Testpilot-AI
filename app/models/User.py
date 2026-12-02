"""User model — platform users and authentication identity."""

import uuid
from datetime import datetime
from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class User(Base):
    """Platform user account."""

    __tablename__ = "users"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid()
    )
    username: Mapped[str] = mapped_column(VARCHAR(100), nullable=False)
    email: Mapped[str] = mapped_column(VARCHAR(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(TEXT, nullable=False)
    role: Mapped[str] = mapped_column(VARCHAR(20), nullable=False, default="developer")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("role IN ('developer', 'admin', 'viewer', 'user')", name="ck_users_role"),
    )
