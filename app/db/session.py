"""Database session factory and engine configuration."""

import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from app.db.base import Base
from app.db.config import get_database_url


def get_engine():
    """Create and return a SQLAlchemy engine."""
    url = get_database_url()
    return create_engine(url, echo=False, future=True)


def get_session_factory():
    """Create and return a sessionmaker bound to the engine."""
    engine = get_engine()
    return sessionmaker(engine, class_=Session, expire_on_commit=False)
