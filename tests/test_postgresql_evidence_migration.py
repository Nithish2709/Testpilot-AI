"""Phase 3.7 integration tests verifying Alembic 0004 & evidence persistence against real PostgreSQL."""

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
from typing import Optional
import uuid
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.exceptions import (
    AppError,
    AuthorizationError,
    ConflictError,
    ValidationDomainError,
)
from app.execution import (
    BrowserAction,
    BrowserStepSpec,
    EngineExecutionResult,
    EngineTaskSpec,
    EngineType,
    EvidenceRef,
    EvidenceType,
    ExecutionRequest,
    ExecutionStatus,
    LocalEvidenceStore,
    StepOutcome,
    StepStatus,
)
from app.models import (
    Application,
    Evidence,
    Project,
    TestConfiguration,
    TestResult,
    TestRun,
    User,
)
from app.repositories.domain import EvidenceRepository
from app.services.evidence_service import EvidenceService

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False

REPO_ROOT = Path(__file__).resolve().parent.parent


def _resolve_safe_test_pg_url() -> str:
    """Resolve dedicated PostgreSQL test database URL (never the primary database)."""
    settings = get_settings()
    raw_url = os.getenv("TEST_DATABASE_URL") or settings.test_database_url
    if not raw_url:
        raw_url = (
            f"postgresql+psycopg2://{settings.db_user}:{settings.db_password}"
            f"@{settings.db_host}:{settings.db_port}/testpilot_ai_test"
        )
    parsed = make_url(raw_url)
    db_name = (parsed.database or "").strip()
    assert db_name and db_name != "testpilot_ai" and "test" in db_name.lower(), (
        f"Refusing to run PostgreSQL migration tests against non-test database '{db_name}'."
    )
    return raw_url


def _pg_connect_params(db_url: str, *, dbname_override: Optional[str] = None) -> dict:
    parsed = make_url(db_url)
    return {
        "host": parsed.host or "localhost",
        "port": int(parsed.port or 5432),
        "user": parsed.username or "postgres",
        "password": parsed.password or "",
        "dbname": dbname_override or (parsed.database or "testpilot_ai_test"),
        "connect_timeout": 2,
    }


def _recreate_pg_database(db_url: str) -> None:
    parsed = make_url(db_url)
    db_name = parsed.database
    assert db_name and db_name != "testpilot_ai" and "test" in db_name.lower()
    admin_conn = psycopg2.connect(**_pg_connect_params(db_url, dbname_override="postgres"))
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with admin_conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (db_name,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
            cur.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        admin_conn.close()


def _drop_pg_database(db_url: str) -> None:
    parsed = make_url(db_url)
    db_name = parsed.database
    assert db_name and db_name != "testpilot_ai" and "test" in db_name.lower()
    admin_conn = psycopg2.connect(**_pg_connect_params(db_url, dbname_override="postgres"))
    admin_conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    try:
        with admin_conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (db_name,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
    finally:
        admin_conn.close()


def _run_alembic(db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _check_postgres_reachable(db_url: str) -> Optional[str]:
    try:
        conn = psycopg2.connect(**_pg_connect_params(db_url, dbname_override="postgres"))
        conn.close()
        return None
    except Exception as exc:
        return f"PostgreSQL server unavailable for Phase 3.7 tests: {type(exc).__name__}: {exc}"


@pytest.fixture(scope="module")
def pg_migrated_engine():
    """Migrate the dedicated PostgreSQL test database to revision 0004 and yield a bound engine."""
    test_url = _resolve_safe_test_pg_url()
    blocker = _check_postgres_reachable(test_url)
    if blocker:
        pytest.skip(blocker)

    _recreate_pg_database(test_url)
    up_res = _run_alembic(test_url, "upgrade", "head")
    assert up_res.returncode == 0, f"alembic upgrade head failed: {up_res.stdout}\n{up_res.stderr}"

    engine = create_engine(test_url, future=True)
    yield engine
    engine.dispose()


@pytest.fixture(scope="function")
def pg_session(pg_migrated_engine):
    """Provide a PostgreSQL session and clean up any test-created rows after each test."""
    SessionLocal = sessionmaker(bind=pg_migrated_engine, class_=Session, expire_on_commit=False)
    created_ids = {
        "evidence": [],
        "test_results": [],
        "test_runs": [],
        "test_configurations": [],
        "projects": [],
        "applications": [],
        "users": [],
    }
    session = SessionLocal()
    session.info["cleanup"] = created_ids
    try:
        yield session
    finally:
        session.rollback()
        # Clean rows in FK-safe order so every test leaves the DB spotless
        for table, pk_col in (
            ("evidence", "evidence_id"),
            ("test_results", "result_id"),
            ("test_runs", "test_run_id"),
            ("test_configurations", "config_id"),
            ("projects", "project_id"),
            ("applications", "application_id"),
            ("users", "user_id"),
        ):
            ids = created_ids[table]
            if ids:
                session.execute(
                    text(f"DELETE FROM {table} WHERE {pk_col} = ANY(:ids)"),
                    {"ids": ids},
                )
        session.commit()
        session.close()


def _seed_pg_run(pg_session: Session, *, role: str = "developer", run_status: str = "running"):
    cleanup = pg_session.info["cleanup"]
    tag = uuid.uuid4().hex[:8]

    user = User(
        username=f"pg_{tag}",
        email=f"pg_{tag}@testpilot.ai",
        password_hash="hashed_pw",
        role=role,
    )
    pg_session.add(user)
    pg_session.flush()
    cleanup["users"].append(user.user_id)

    app = Application(
        owner_id=user.user_id,
        application_name=f"PG App {tag}",
        application_url="https://authorized-app.example.com",
        application_type="web",
    )
    pg_session.add(app)
    pg_session.flush()
    cleanup["applications"].append(app.application_id)

    project = Project(
        user_id=user.user_id,
        application_id=app.application_id,
        project_name=f"PG Project {tag}",
    )
    pg_session.add(project)
    pg_session.flush()
    cleanup["projects"].append(project.project_id)

    cfg = TestConfiguration(
        project_id=project.project_id,
        config_name=f"PG Cfg {tag}",
        virtual_users=2,
        duration_seconds=30,
        test_type="functional",
        ramp_up_seconds=0,
    )
    pg_session.add(cfg)
    pg_session.flush()
    cleanup["test_configurations"].append(cfg.config_id)

    run = TestRun(
        project_id=project.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 30},
        status=run_status,
        started_at=datetime.now(timezone.utc),
    )
    pg_session.add(run)
    pg_session.flush()
    cleanup["test_runs"].append(run.test_run_id)
    pg_session.commit()
    return user, project, run


def _make_screenshot_ref(store: LocalEvidenceStore, run_id: uuid.UUID, step_order: int = 1) -> EvidenceRef:
    stored = store.save_artifact(
        test_run_id=run_id,
        artifact_kind="screenshot",
        step_order=step_order,
        content=b"\x89PNG\r\n\x1a\npg_png_payload_9876",
        extension="png",
        content_type="image/png",
    )
    return EvidenceRef(
        evidence_id=stored.evidence_id,
        evidence_type=EvidenceType.SCREENSHOT,
        storage_path=stored.storage_path,
        content_type=stored.content_type,
        step_id=f"pg-step-{step_order}",
        step_name=f"PG Step {step_order} Screenshot",
        file_size_bytes=stored.file_size_bytes,
        captured_at=stored.captured_at,
        metadata={"task_id": "pg-task-1", "full_page": True},
    )


def _make_dom_ref(store: LocalEvidenceStore, run_id: uuid.UUID, step_order: int = 2) -> EvidenceRef:
    payload = b'{"schema": "testpilot.dom_snapshot.v1", "empty": false, "accessibility_tree": "- document:"}'
    stored = store.save_artifact(
        test_run_id=run_id,
        artifact_kind="dom_snapshot",
        step_order=step_order,
        content=payload,
        extension="json",
        content_type="application/json",
    )
    return EvidenceRef(
        evidence_id=stored.evidence_id,
        evidence_type=EvidenceType.DOM_SNAPSHOT,
        storage_path=stored.storage_path,
        content_type=stored.content_type,
        step_id=f"pg-step-{step_order}",
        step_name=f"PG Step {step_order} DOM",
        file_size_bytes=stored.file_size_bytes,
        captured_at=stored.captured_at,
        metadata={"task_id": "pg-task-1", "redacted_fields_count": 2},
    )


# ---------------------------------------------------------------------------
# Migration 0004 Schema & Pre-Existing Data Preservation Verification
# ---------------------------------------------------------------------------


def test_pg_alembic_upgrade_head_schema_and_existing_data_preservation():
    """Verify 0001..0004 upgrade cleanly on PostgreSQL 18, preserve existing rows, and create exact schema."""
    base_url = _resolve_safe_test_pg_url()
    blocker = _check_postgres_reachable(base_url)
    if blocker:
        pytest.skip(blocker)

    ephemeral_db_name = f"testpilot_ai_mig_{uuid.uuid4().hex[:8]}_test"
    ephemeral_url = make_url(base_url).set(database=ephemeral_db_name).render_as_string(hide_password=False)

    try:
        _recreate_pg_database(ephemeral_url)

        # 1. Migrate to 0003 first and seed pre-0004 Evidence data
        up_0003 = _run_alembic(ephemeral_url, "upgrade", "0003_stage7_updates")
        assert up_0003.returncode == 0, f"upgrade to 0003 failed:\n{up_0003.stdout}\n{up_0003.stderr}"

        legacy_evidence_id = uuid.uuid4()
        legacy_run_id = uuid.uuid4()
        legacy_result_id = uuid.uuid4()
        legacy_path = f"run-{legacy_run_id}/screenshot_s0001_legacy000001.png"

        conn = psycopg2.connect(**_pg_connect_params(ephemeral_url))
        try:
            with conn:
                with conn.cursor() as cur:
                    user_id = uuid.uuid4()
                    app_id = uuid.uuid4()
                    project_id = uuid.uuid4()
                    cfg_id = uuid.uuid4()
                    cur.execute(
                        "INSERT INTO users (user_id, username, email, password_hash, role) VALUES (%s, %s, %s, %s, %s)",
                        (str(user_id), "legacy_user", "legacy@testpilot.ai", "hash", "developer"),
                    )
                    cur.execute(
                        "INSERT INTO applications (application_id, owner_id, application_name, application_url, application_type) VALUES (%s, %s, %s, %s, %s)",
                        (str(app_id), str(user_id), "Legacy App", "https://authorized-app.example.com", "web"),
                    )
                    cur.execute(
                        "INSERT INTO projects (project_id, user_id, application_id, project_name, status) VALUES (%s, %s, %s, %s, %s)",
                        (str(project_id), str(user_id), str(app_id), "Legacy Project", "active"),
                    )
                    cur.execute(
                        "INSERT INTO test_configurations (config_id, project_id, config_name, virtual_users, duration_seconds, test_type, ramp_up_seconds) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (str(cfg_id), str(project_id), "Legacy Cfg", 10, 60, "functional", 0),
                    )
                    cur.execute(
                        "INSERT INTO test_runs (test_run_id, project_id, config_id, configuration_snapshot, status) VALUES (%s, %s, %s, %s, %s)",
                        (str(legacy_run_id), str(project_id), str(cfg_id), '{"virtual_users": 10}', "completed"),
                    )
                    cur.execute(
                        "INSERT INTO test_results (result_id, test_run_id, test_name, status) VALUES (%s, %s, %s, %s)",
                        (str(legacy_result_id), str(legacy_run_id), "Legacy Check", "passed"),
                    )
                    cur.execute(
                        "INSERT INTO evidence (evidence_id, test_run_id, result_id, evidence_type, storage_path, content_type) VALUES (%s, %s, %s, %s, %s, %s)",
                        (str(legacy_evidence_id), str(legacy_run_id), str(legacy_result_id), "screenshot", legacy_path, "image/png"),
                    )
        finally:
            conn.close()

        # 2. Apply migration 0004 via `alembic upgrade head`
        up_head = _run_alembic(ephemeral_url, "upgrade", "head")
        assert up_head.returncode == 0, f"alembic upgrade head failed:\n{up_head.stdout}\n{up_head.stderr}"

        cur_res = _run_alembic(ephemeral_url, "current")
        assert cur_res.returncode == 0
        assert "0007_report_export_lifecycle (head)" in cur_res.stdout

        # 3. Inspect actual PostgreSQL columns, constraints, indexes, and legacy row survival
        conn = psycopg2.connect(**_pg_connect_params(ephemeral_url))
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT column_name, udt_name, character_maximum_length, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = 'public' AND table_name = 'evidence'
                    ORDER BY ordinal_position
                    """
                )
                cols = {row[0]: (row[1], row[2], row[3]) for row in cur.fetchall()}

                assert cols["step_id"] == ("varchar", 100, "YES")
                assert cols["file_size_bytes"] == ("int4", None, "YES")
                assert cols["captured_at"] == ("timestamptz", None, "YES")
                assert cols["evidence_metadata"] == ("jsonb", None, "YES")

                cur.execute(
                    "SELECT conname, contype, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'public.evidence'::regclass"
                )
                constraints = {row[0]: (row[1], row[2]) for row in cur.fetchall()}
                assert "ck_evidence_file_size_non_neg" in constraints
                assert "file_size_bytes >= 0" in constraints["ck_evidence_file_size_non_neg"][1]
                assert "uq_evidence_run_storage_path" in constraints
                assert constraints["uq_evidence_run_storage_path"][0] == "u"

                cur.execute(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'evidence'"
                )
                indexes = {row[0]: row[1] for row in cur.fetchall()}
                assert "idx_evidence_test_run_id" in indexes
                assert "idx_evidence_result_id" in indexes
                assert "uq_evidence_run_storage_path" in indexes

                # Confirm pre-existing evidence record survived migration intact
                cur.execute(
                    "SELECT evidence_id, test_run_id, result_id, evidence_type, storage_path, content_type, step_id, file_size_bytes, captured_at, evidence_metadata FROM evidence WHERE evidence_id = %s",
                    (str(legacy_evidence_id),),
                )
                row = cur.fetchone()
                assert row is not None
                assert uuid.UUID(str(row[0])) == legacy_evidence_id
                assert uuid.UUID(str(row[1])) == legacy_run_id
                assert uuid.UUID(str(row[2])) == legacy_result_id
                assert row[3] == "screenshot"
                assert row[4] == legacy_path
                assert row[5] == "image/png"
                assert row[6] is None and row[7] is None and row[8] is None and row[9] is None
        finally:
            conn.close()

        # 4. Verify reversible downgrade to 0003 and clean re-upgrade to 0004
        down_res = _run_alembic(ephemeral_url, "downgrade", "0003_stage7_updates")
        assert down_res.returncode == 0, f"downgrade failed:\n{down_res.stdout}\n{down_res.stderr}"
        reup_res = _run_alembic(ephemeral_url, "upgrade", "head")
        assert reup_res.returncode == 0, f"re-upgrade failed:\n{reup_res.stdout}\n{reup_res.stderr}"
    finally:
        _drop_pg_database(ephemeral_url)


# ---------------------------------------------------------------------------
# PostgreSQL Evidence Persistence, Constraints & Ownership Tests
# ---------------------------------------------------------------------------


def test_pg_persist_screenshot_dom_and_retrieve_by_run_and_result(pg_session: Session, tmp_path: Path):
    user, _, run = _seed_pg_run(pg_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "pg_ev")

    res_row = TestResult(test_run_id=run.test_run_id, test_name="PG Functional Assert", status="passed")
    pg_session.add(res_row)
    pg_session.flush()
    pg_session.info["cleanup"]["test_results"].append(res_row.result_id)
    pg_session.commit()

    ss_ref = _make_screenshot_ref(store, run.test_run_id, step_order=1)
    dom_ref = _make_dom_ref(store, run.test_run_id, step_order=2)
    workflow_id = uuid.uuid4()

    engine_result = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.COMPLETED,
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
        step_outcomes=[
            StepOutcome(
                task_id="pg-task-1",
                step_id="pg-step-1",
                step_order=1,
                test_name="PG Shot",
                status=StepStatus.PASSED,
                evidence=[ss_ref],
            ),
            StepOutcome(
                task_id="pg-task-1",
                step_id="pg-step-2",
                step_order=2,
                test_name="PG DOM",
                status=StepStatus.PASSED,
                evidence=[dom_ref],
            ),
        ],
        evidence=[ss_ref, dom_ref],
    )
    request = ExecutionRequest(
        test_run_id=run.test_run_id,
        project_id=run.project_id,
        target_base_url="https://authorized-app.example.com",
        tasks=[
            EngineTaskSpec(
                task_id="pg-task-1",
                workflow_id=workflow_id,
                engine_type=EngineType.PLAYWRIGHT,
                steps=[BrowserStepSpec(step_order=1, action=BrowserAction.SCREENSHOT)],
            )
        ],
    )

    persisted = EvidenceService.persist_engine_result(
        pg_session,
        test_run_id=run.test_run_id,
        engine_result=engine_result,
        evidence_store=store,
        execution_request=request,
        result_id_by_step_id={"pg-step-1": res_row.result_id},
        current_user=user,
    )
    pg_session.info["cleanup"]["evidence"].extend([p.evidence_id for p in persisted])

    assert len(persisted) == 2
    by_id = {str(p.evidence_id): p for p in persisted}
    assert by_id[ss_ref.evidence_id].evidence_type == "screenshot"
    assert by_id[ss_ref.evidence_id].result_id == res_row.result_id
    assert by_id[ss_ref.evidence_id].step_id == "pg-step-1"
    assert by_id[ss_ref.evidence_id].file_size_bytes == ss_ref.file_size_bytes
    assert by_id[ss_ref.evidence_id].evidence_metadata["workflow_id"] == str(workflow_id)
    assert by_id[dom_ref.evidence_id].evidence_type == "dom_snapshot"
    assert by_id[dom_ref.evidence_id].result_id is None

    run_items, run_meta = EvidenceService.list_by_run(
        pg_session, test_run_id=run.test_run_id, current_user=user, evidence_store=store
    )
    assert run_meta["total_items"] == 2
    assert len(run_items) == 2

    res_items, res_meta = EvidenceService.list_by_result(
        pg_session, result_id=res_row.result_id, current_user=user, evidence_store=store
    )
    assert res_meta["total_items"] == 1
    assert res_items[0].evidence_id == uuid.UUID(ss_ref.evidence_id)

    fetched, raw_bytes = EvidenceService.retrieve_artifact_bytes(
        pg_session,
        evidence_id=uuid.UUID(dom_ref.evidence_id),
        current_user=user,
        evidence_store=store,
    )
    assert fetched.storage_path == dom_ref.storage_path
    assert b"testpilot.dom_snapshot.v1" in raw_bytes


def test_pg_duplicate_evidence_handling_and_unique_storage_path_constraint(pg_session: Session, tmp_path: Path):
    user, _, run = _seed_pg_run(pg_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "pg_dup")
    ss_ref = _make_screenshot_ref(store, run.test_run_id, step_order=1)

    first = EvidenceService.persist_evidence_ref(
        pg_session,
        test_run_id=run.test_run_id,
        evidence_ref=ss_ref,
        evidence_store=store,
        current_user=user,
    )
    pg_session.info["cleanup"]["evidence"].append(first.evidence_id)

    # Idempotent replay returns existing row cleanly without duplicates
    replay = EvidenceService.persist_evidence_ref(
        pg_session,
        test_run_id=run.test_run_id,
        evidence_ref=ss_ref,
        evidence_store=store,
        current_user=user,
        on_duplicate="ignore",
    )
    assert replay.evidence_id == first.evidence_id
    assert len(EvidenceRepository.list_all_by_run(pg_session, run.test_run_id)) == 1

    # Strict mode raises ConflictError
    with pytest.raises(ConflictError) as dup_exc:
        EvidenceService.persist_evidence_ref(
            pg_session,
            test_run_id=run.test_run_id,
            evidence_ref=ss_ref,
            evidence_store=store,
            current_user=user,
            on_duplicate="raise",
        )
    assert dup_exc.value.code == "DUPLICATE_EVIDENCE"

    # PostgreSQL unique constraint uq_evidence_run_storage_path rejects duplicate (test_run_id, storage_path) at SQL level
    pg_session.add(
        Evidence(
            evidence_id=uuid.uuid4(),
            test_run_id=run.test_run_id,
            evidence_type="screenshot",
            storage_path=ss_ref.storage_path,
            content_type="image/png",
        )
    )
    with pytest.raises(IntegrityError) as pg_uq_exc:
        pg_session.commit()
    assert "uq_evidence_run_storage_path" in str(pg_uq_exc.value)
    pg_session.rollback()


def test_pg_invalid_file_size_constraint_rejected(pg_session: Session):
    _, _, run = _seed_pg_run(pg_session)

    # Negative file_size_bytes must fail PostgreSQL ck_evidence_file_size_non_neg check constraint
    bad_ev = Evidence(
        evidence_id=uuid.uuid4(),
        test_run_id=run.test_run_id,
        evidence_type="screenshot",
        storage_path=f"run-{run.test_run_id}/screenshot_s0001_badsize00001.png",
        content_type="image/png",
        file_size_bytes=-1,
    )
    pg_session.add(bad_ev)
    with pytest.raises(IntegrityError) as exc_info:
        pg_session.commit()
    assert "ck_evidence_file_size_non_neg" in str(exc_info.value)
    pg_session.rollback()


def test_pg_transaction_rollback_and_missing_artifact_rejection(pg_session: Session, tmp_path: Path, monkeypatch):
    user, _, run = _seed_pg_run(pg_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "pg_rollback")

    valid_ref = _make_screenshot_ref(store, run.test_run_id, step_order=1)
    missing_ref = EvidenceRef(
        evidence_id=str(uuid.uuid4()),
        evidence_type=EvidenceType.DOM_SNAPSHOT,
        storage_path=f"run-{run.test_run_id}/dom_snapshot_s0002_missing000001.json",
        content_type="application/json",
        step_id="pg-step-2",
        file_size_bytes=25,
    )

    # 1. Missing artifact in batch rejects entire batch before committing anything to PostgreSQL
    with pytest.raises(ValidationDomainError) as exc_info:
        EvidenceService.persist_engine_result(
            pg_session,
            test_run_id=run.test_run_id,
            engine_result=EngineExecutionResult(
                engine_type=EngineType.PLAYWRIGHT,
                status=ExecutionStatus.COMPLETED,
                evidence=[valid_ref, missing_ref],
            ),
            evidence_store=store,
            current_user=user,
        )
    assert exc_info.value.code == "EVIDENCE_ARTIFACT_MISSING"
    assert EvidenceRepository.list_all_by_run(pg_session, run.test_run_id) == []

    # 2. Database commit failure rolls back PostgreSQL transaction cleanly with 0 rows committed
    monkeypatch.setattr(
        pg_session,
        "commit",
        lambda: (_ for _ in ()).throw(SQLAlchemyError("simulated postgresql commit failure")),
    )
    with pytest.raises(AppError) as db_err:
        EvidenceService.persist_evidence_ref(
            pg_session,
            test_run_id=run.test_run_id,
            evidence_ref=valid_ref,
            evidence_store=store,
            current_user=user,
        )
    assert db_err.value.code == "EVIDENCE_PERSISTENCE_FAILED"
    monkeypatch.undo()
    assert EvidenceRepository.list_all_by_run(pg_session, run.test_run_id) == []


def test_pg_evidence_ownership_enforcement(pg_session: Session, tmp_path: Path):
    owner, _, run = _seed_pg_run(pg_session, role="developer")
    other_user, _, _ = _seed_pg_run(pg_session, role="developer")
    viewer_user = User(
        username=f"pg_viewer_{uuid.uuid4().hex[:6]}",
        email=f"pg_viewer_{uuid.uuid4().hex[:6]}@testpilot.ai",
        password_hash="hash",
        role="viewer",
    )
    pg_session.add(viewer_user)
    pg_session.flush()
    pg_session.info["cleanup"]["users"].append(viewer_user.user_id)

    res_row = TestResult(test_run_id=run.test_run_id, test_name="PG RBAC Check", status="passed")
    pg_session.add(res_row)
    pg_session.flush()
    pg_session.info["cleanup"]["test_results"].append(res_row.result_id)
    pg_session.commit()

    store = LocalEvidenceStore(root_dir=tmp_path / "pg_rbac")
    ss_ref = _make_screenshot_ref(store, run.test_run_id, step_order=1)
    persisted = EvidenceService.persist_evidence_ref(
        pg_session,
        test_run_id=run.test_run_id,
        evidence_ref=ss_ref,
        result_id=res_row.result_id,
        evidence_store=store,
        current_user=owner,
    )
    pg_session.info["cleanup"]["evidence"].append(persisted.evidence_id)

    with pytest.raises(AuthorizationError):
        EvidenceService.get_evidence_or_403(
            pg_session, evidence_id=persisted.evidence_id, current_user=other_user
        )
    with pytest.raises(AuthorizationError):
        EvidenceService.list_by_run(
            pg_session, test_run_id=run.test_run_id, current_user=other_user
        )
    with pytest.raises(AuthorizationError):
        EvidenceService.list_by_result(
            pg_session, result_id=res_row.result_id, current_user=other_user
        )
    with pytest.raises(AuthorizationError):
        EvidenceService.retrieve_artifact_bytes(
            pg_session,
            evidence_id=persisted.evidence_id,
            current_user=other_user,
            evidence_store=store,
        )
    with pytest.raises(AuthorizationError):
        EvidenceService.persist_evidence_ref(
            pg_session,
            test_run_id=run.test_run_id,
            evidence_ref=ss_ref,
            evidence_store=store,
            current_user=viewer_user,
        )
