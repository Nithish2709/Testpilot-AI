"""Shared Pytest fixtures for API, Security, and Gateway tests."""

import os
import sqlite3
import sys
import uuid
from typing import Generator
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.api.deps import get_db_session
from app.core.cache import get_cache_backend
from app.core.config import get_settings
from app.db.base import Base
import app.models  # noqa: F401
from app.main import create_app


@pytest.fixture(scope="function")
def test_db_engine():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )

    @event.listens_for(engine, "connect")
    def _sqlite_setup(dbapi_conn, _):
        if isinstance(dbapi_conn, sqlite3.Connection):
            dbapi_conn.execute("PRAGMA foreign_keys=ON")
            dbapi_conn.create_function("gen_random_uuid", 0, lambda: str(uuid.uuid4()))

    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)


@pytest.fixture(scope="function")
def api_db_session(test_db_engine) -> Generator[Session, None, None]:
    TestingSession = sessionmaker(bind=test_db_engine, class_=Session, expire_on_commit=False)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(scope="function")
def client(api_db_session: Session) -> Generator[TestClient, None, None]:
    get_cache_backend().reset_memory()
    get_cache_backend()._redis_available = False  # Isolate tests from external Redis daemon

    app = create_app()

    def _override_db():
        yield api_db_session

    app.dependency_overrides[get_db_session] = _override_db
    with TestClient(app) as tc:
        yield tc

    app.dependency_overrides.clear()
    get_settings.cache_clear()
