"""Configuration module — environment variables and settings."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def get_database_url() -> str:
    """Return the database URL from environment variables."""
    return os.getenv(
        "DATABASE_URL",
        f"postgresql+psycopg://{os.getenv('DB_USER', 'testpilot')}:"
        f"{os.getenv('DB_PASSWORD', 'testpilot')}@"
        f"{os.getenv('DB_HOST', 'localhost')}:"
        f"{os.getenv('DB_PORT', '5432')}/"
        f"{os.getenv('DB_NAME', 'testpilot_ai')}",
    )


def get_test_database_url() -> str:
    """Return the test database URL from environment variables."""
    return os.getenv(
        "TEST_DATABASE_URL",
        f"postgresql+psycopg://{os.getenv('DB_USER', 'testpilot')}:"
        f"{os.getenv('DB_PASSWORD', 'testpilot')}@"
        f"{os.getenv('DB_HOST', 'localhost')}:"
        f"{os.getenv('DB_PORT', '5432')}/"
        f"{os.getenv('DB_NAME', 'testpilot_ai_test')}",
    )