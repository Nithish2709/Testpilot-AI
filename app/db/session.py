"""Database session factory and engine configuration."""

from contextlib import contextmanager
from typing import Generator
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from app.db.base import Base
from app.db.config import get_database_url


def get_engine(url: str | None = None, echo: bool = False):
    """Create and return a SQLAlchemy engine with connection pooling."""
    db_url = url or get_database_url()
    connect_args = {}
    if db_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        return create_engine(db_url, echo=echo, connect_args=connect_args)
    return create_engine(
        db_url,
        echo=echo,
        pool_size=10,
        max_overflow=20,
        pool_pre_ping=True,
        pool_recycle=1800,
    )


def get_session_factory(engine=None):
    """Create and return a sessionmaker bound to the engine."""
    eng = engine or get_engine()
    return sessionmaker(bind=eng, class_=Session, expire_on_commit=False)


@contextmanager
def get_db(engine=None) -> Generator[Session, None, None]:
    """Context manager for acquiring and safely releasing a database session."""
    session_factory = get_session_factory(engine)
    session = session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
