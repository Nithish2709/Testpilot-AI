"""User model — platform users and authentication identity."""

from sqlalchemy import UUID, VARCHAR, TEXT, DateTime, func, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class User(Base):
    """Platform user account."""

    __tablename__ = "users"

    user_id: Mapped[UUID] = mapped_column(
        sa_type=UUID(as_uuid=False), primary_key=True,
        server_default=func.gen_random_uuid()
    )
    username: Mapped[str] = mapped_column(
        sa_type=VARCHAR(100), nullable=False
    )
    email: Mapped[str] = mapped_column(
        sa_type=VARCHAR(255), unique=True, nullable=False
    )
    password_hash: Mapped[str] = mapped_column(
        sa_type=TEXT, nullable=False
    )
    role: Mapped[str] = mapped_column(
        sa_type=VARCHAR(20), nullable=False, default="user"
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
            "role IN ('user', 'admin')", name="ck_users_role"
        ),
    )