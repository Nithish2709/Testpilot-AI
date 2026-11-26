"""Configuration module — environment variables and settings for TestPilot AI."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def get_database_url() -> str:
    """Return the primary PostgreSQL database URL."""
    return os.getenv(
        "DATABASE_URL",
        f"postgresql+psycopg2://{os.getenv('DB_USER', 'postgres')}:"
        f"{os.getenv('DB_PASSWORD', '2796')}@"
        f"{os.getenv('DB_HOST', 'localhost')}:"
        f"{os.getenv('DB_PORT', '5432')}/"
        f"{os.getenv('DB_NAME', 'testpilot_ai')}",
    )


def get_test_database_url() -> str:
    """Return the test database URL."""
    return os.getenv(
        "TEST_DATABASE_URL",
        f"postgresql+psycopg2://{os.getenv('DB_USER', 'postgres')}:"
        f"{os.getenv('DB_PASSWORD', '2796')}@"
        f"{os.getenv('DB_HOST', 'localhost')}:"
        f"{os.getenv('DB_PORT', '5432')}/"
        f"{os.getenv('DB_NAME', 'testpilot_ai_test')}",
    )
