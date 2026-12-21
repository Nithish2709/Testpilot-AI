"""Phase 4.12: PostgreSQL Alembic migration 0005 upgrade/downgrade and JSONB verification."""

import os
from pathlib import Path
import uuid
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from app.core.config import get_settings

REPO_ROOT = Path(__file__).resolve().parent.parent


def _postgres_url() -> str:
    return os.getenv("TEST_DATABASE_URL") or get_settings().database_url


def _pg_available(url: str) -> bool:
    if not url.startswith("postgresql"):
        return False
    try:
        eng = create_engine(url, connect_args={"connect_timeout": 2})
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        eng.dispose()
        return True
    except Exception:
        return False


def test_pg_migration_0005_upgrade_and_downgrade():
    base_url = _postgres_url()
    if not _pg_available(base_url):
        pytest.skip("Live PostgreSQL is unavailable; migration 0005 PG verification skipped.")

    # Use an isolated temporary database so the primary application database is never touched
    db_name = f"testpilot_m0005_{uuid.uuid4().hex[:8]}"
    admin_url = base_url.rsplit("/", 1)[0] + "/postgres"
    test_url = base_url.rsplit("/", 1)[0] + f"/{db_name}"

    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{db_name}"'))

        cfg = Config(str(REPO_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        cfg.set_main_option("sqlalchemy.url", test_url)

        prev_db_url = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = test_url
        try:
            get_settings.cache_clear()
            command.upgrade(cfg, "0005_report_intelligence")

            eng = create_engine(test_url)
            try:
                insp = inspect(eng)
                cols = {c["name"]: c for c in insp.get_columns("reports")}
                assert "intelligence_snapshot" in cols
                assert "JSONB" in str(cols["intelligence_snapshot"]["type"]).upper()
                assert cols["intelligence_snapshot"]["nullable"] is True
                assert "intelligence_schema_version" in cols
                assert "intelligence_generated_at" in cols

                uniques = {u["name"] for u in insp.get_unique_constraints("reports")}
                assert "uq_reports_run_storage_path" in uniques
            finally:
                eng.dispose()

            # Verify downgrade cleanly restores revision 0004
            command.downgrade(cfg, "0004_evidence_metadata")
            eng2 = create_engine(test_url)
            try:
                insp2 = inspect(eng2)
                cols2 = {c["name"] for c in insp2.get_columns("reports")}
                assert "intelligence_snapshot" not in cols2
                assert "intelligence_schema_version" not in cols2
                assert "intelligence_generated_at" not in cols2
            finally:
                eng2.dispose()

            # Re-upgrade to head
            command.upgrade(cfg, "head")
        finally:
            if prev_db_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev_db_url
            get_settings.cache_clear()
    finally:
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    f"WHERE datname = '{db_name}' AND pid <> pg_backend_pid()"
                )
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}"'))
        admin_engine.dispose()
