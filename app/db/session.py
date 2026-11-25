"""Database session factory and engine configuration."""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase

from .config import get_database_url


def get_database_url() -> str:
    """Return the database URL from environment variables."""
    import os
    url = os.getenv("DATABASE_URL", "postgresql+psycopg://testpilot:testpilot@localhost:5432/testpilot_ai")
    return url


def get_engine():
    """Create and return a SQLAlchemy engine."""
    url = get_database_url()
    return create_engine(url, echo=False, future=True)


def get_session_factory():
    """Create and return a sessionmaker bound to the engine."""
    engine = get_engine()
    return sessionmaker(engine, class_=Session, expire_on_commit=False)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy model declarations."""

    pass