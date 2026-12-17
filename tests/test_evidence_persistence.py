"""Focused Phase 3.6 tests: PostgreSQL evidence persistence, failure handling, orphan cleanup, and RBAC security."""

from datetime import datetime, timezone
from pathlib import Path
import sys
import threading
from typing import Optional
import uuid
import pytest
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AppError,
    AuthorizationError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.execution import (
    BrowserAction,
    BrowserScreenshotConfig,
    BrowserStepSpec,
    DomSnapshotConfig,
    EngineExecutionResult,
    EngineTaskSpec,
    EngineType,
    EvidenceRef,
    EvidenceType,
    ExecutionManager,
    ExecutionRequest,
    ExecutionStatus,
    LocalEvidenceStore,
    PlaywrightExecutionEngine,
    StepOutcome,
    StepStatus,
    register_playwright_engine,
)
from app.models import Application, Evidence, Project, TestConfiguration, TestResult, TestRun, User
from app.repositories.domain import EvidenceRepository
from app.services.evidence_service import EvidenceService

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False

HARNESS_PATH = Path(__file__).resolve().parent / "playwright_test_harness.py"
HAS_CHROMIUM = PlaywrightExecutionEngine().health_check().available


def _seed_user_project_and_run(
    db: Session,
    *,
    role: str = "developer",
    run_status: str = "running",
    suffix: Optional[str] = None,
):
    tag = suffix or uuid.uuid4().hex[:8]
    user = User(
        username=f"user_{tag}",
        email=f"user_{tag}@testpilot.ai",
        password_hash="hashed_pw",
        role=role,
    )
    db.add(user)
    db.flush()

    app = Application(
        owner_id=user.user_id,
        application_name=f"App {tag}",
        application_url="https://authorized-app.example",
        application_type="web",
    )
    db.add(app)
    db.flush()

    project = Project(
        user_id=user.user_id,
        application_id=app.application_id,
        project_name=f"Project {tag}",
    )
    db.add(project)
    db.flush()

    cfg = TestConfiguration(
        project_id=project.project_id,
        config_name=f"Cfg {tag}",
        virtual_users=2,
        duration_seconds=30,
        test_type="functional",
        ramp_up_seconds=0,
    )
    db.add(cfg)
    db.flush()

    run = TestRun(
        project_id=project.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 30},
        status=run_status,
        started_at=datetime.now(timezone.utc),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return user, project, run


def _make_screenshot_ref(store: LocalEvidenceStore, run_id: uuid.UUID, step_order: int = 1) -> EvidenceRef:
    stored = store.save_artifact(
        test_run_id=run_id,
        artifact_kind="screenshot",
        step_order=step_order,
        content=b"\x89PNG\r\n\x1a\nfake_png_payload_1234",
        extension="png",
        content_type="image/png",
    )
    return EvidenceRef(
        evidence_id=stored.evidence_id,
        evidence_type=EvidenceType.SCREENSHOT,
        storage_path=stored.storage_path,
        content_type=stored.content_type,
        step_id=f"step-{step_order}",
        step_name=f"Step {step_order} Screenshot",
        file_size_bytes=stored.file_size_bytes,
        captured_at=stored.captured_at,
        metadata={"task_id": "task-1", "full_page": False, "filename": stored.filename},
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
        step_id=f"step-{step_order}",
        step_name=f"Step {step_order} DOM",
        file_size_bytes=stored.file_size_bytes,
        captured_at=stored.captured_at,
        metadata={"task_id": "task-1", "redacted_fields_count": 1},
    )


# ---------------------------------------------------------------------------
# Persistence & Retrieval Tests
# ---------------------------------------------------------------------------


def test_persist_screenshot_dom_and_associate_with_run_and_result(api_db_session: Session, tmp_path: Path):
    user, _, run = _seed_user_project_and_run(api_db_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_root")

    res_row = TestResult(
        test_run_id=run.test_run_id,
        test_name="Verify Form Screen",
        status="passed",
    )
    api_db_session.add(res_row)
    api_db_session.commit()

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
                task_id="task-1",
                step_id="step-1",
                step_order=1,
                test_name="Take Screenshot",
                status=StepStatus.PASSED,
                evidence=[ss_ref],
            ),
            StepOutcome(
                task_id="task-1",
                step_id="step-2",
                step_order=2,
                test_name="Capture DOM",
                status=StepStatus.PASSED,
                evidence=[dom_ref],
            ),
        ],
        # Duplicate top-level list mirrors Phase 3.5 playwright_worker output
        evidence=[ss_ref, dom_ref],
    )
    request = ExecutionRequest(
        test_run_id=run.test_run_id,
        project_id=run.project_id,
        target_base_url="https://authorized-app.example",
        tasks=[
            EngineTaskSpec(
                task_id="task-1",
                workflow_id=workflow_id,
                engine_type=EngineType.PLAYWRIGHT,
                steps=[BrowserStepSpec(step_order=1, action=BrowserAction.SCREENSHOT)],
            )
        ],
    )

    saved = EvidenceService.persist_engine_result(
        api_db_session,
        test_run_id=run.test_run_id,
        engine_result=engine_result,
        evidence_store=store,
        execution_request=request,
        result_id_by_step_id={"step-1": res_row.result_id},
        current_user=user,
    )

    assert len(saved) == 2
    by_id = {str(item.evidence_id): item for item in saved}
    assert by_id[ss_ref.evidence_id].evidence_type == "screenshot"
    assert by_id[ss_ref.evidence_id].content_type == "image/png"
    assert by_id[ss_ref.evidence_id].result_id == res_row.result_id
    assert by_id[ss_ref.evidence_id].step_id == "step-1"
    assert by_id[ss_ref.evidence_id].file_size_bytes == ss_ref.file_size_bytes
    assert by_id[ss_ref.evidence_id].evidence_metadata["workflow_id"] == str(workflow_id)
    assert by_id[dom_ref.evidence_id].evidence_type == "dom_snapshot"
    assert by_id[dom_ref.evidence_id].content_type == "application/json"
    assert by_id[dom_ref.evidence_id].result_id is None

    # Retrieval by run & by result
    run_items, run_meta = EvidenceService.list_by_run(
        api_db_session, test_run_id=run.test_run_id, current_user=user, evidence_store=store
    )
    assert run_meta["total_items"] == 2
    assert len(run_items) == 2

    result_items, res_meta = EvidenceService.list_by_result(
        api_db_session, result_id=res_row.result_id, current_user=user, evidence_store=store
    )
    assert res_meta["total_items"] == 1
    assert result_items[0].evidence_id == uuid.UUID(ss_ref.evidence_id)

    fetched_out, raw_bytes = EvidenceService.retrieve_artifact_bytes(
        api_db_session,
        evidence_id=uuid.UUID(dom_ref.evidence_id),
        current_user=user,
        evidence_store=store,
    )
    assert fetched_out.storage_path == dom_ref.storage_path
    assert b"testpilot.dom_snapshot.v1" in raw_bytes


def test_duplicate_prevention_idempotent_and_strict(api_db_session: Session, tmp_path: Path):
    user, _, run = _seed_user_project_and_run(api_db_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_dup")
    ss_ref = _make_screenshot_ref(store, run.test_run_id, step_order=1)

    first = EvidenceService.persist_evidence_ref(
        api_db_session,
        test_run_id=run.test_run_id,
        evidence_ref=ss_ref,
        evidence_store=store,
        current_user=user,
    )
    second = EvidenceService.persist_evidence_ref(
        api_db_session,
        test_run_id=run.test_run_id,
        evidence_ref=ss_ref,
        evidence_store=store,
        current_user=user,
        on_duplicate="ignore",
    )
    assert first.evidence_id == second.evidence_id
    assert len(EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id)) == 1

    with pytest.raises(ConflictError) as exc_info:
        EvidenceService.persist_evidence_ref(
            api_db_session,
            test_run_id=run.test_run_id,
            evidence_ref=ss_ref,
            evidence_store=store,
            current_user=user,
            on_duplicate="raise",
        )
    assert exc_info.value.code == "DUPLICATE_EVIDENCE"

    # Different evidence_id pointing to the same (test_run_id, storage_path) is also deduplicated
    cloned_ref = ss_ref.model_copy(update={"evidence_id": str(uuid.uuid4())})
    with pytest.raises(ConflictError):
        EvidenceService.persist_evidence_ref(
            api_db_session,
            test_run_id=run.test_run_id,
            evidence_ref=cloned_ref,
            evidence_store=store,
            current_user=user,
            on_duplicate="raise",
        )
    assert len(EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id)) == 1

    # Reusing the same evidence_id for a DIFFERENT test_run is always rejected
    user2, _, run2 = _seed_user_project_and_run(api_db_session)
    stored2 = store.save_artifact(
        test_run_id=run2.test_run_id,
        artifact_kind="screenshot",
        step_order=1,
        content=b"pngbytes",
        extension="png",
        content_type="image/png",
    )
    conflict_ref = EvidenceRef(
        evidence_id=ss_ref.evidence_id,
        evidence_type=EvidenceType.SCREENSHOT,
        storage_path=stored2.storage_path,
        content_type="image/png",
        file_size_bytes=stored2.file_size_bytes,
    )
    with pytest.raises(ConflictError) as conflict_err:
        EvidenceService.persist_evidence_ref(
            api_db_session,
            test_run_id=run2.test_run_id,
            evidence_ref=conflict_ref,
            evidence_store=store,
            current_user=user2,
        )
    assert conflict_err.value.code == "EVIDENCE_ID_CONFLICT"


@pytest.mark.skipif(not HAS_CHROMIUM, reason="Chromium browser binary is not installed.")
def test_real_chromium_evidence_persists_to_database(api_db_session: Session, tmp_path: Path):
    user, project, run = _seed_user_project_and_run(api_db_session)
    ev_root = tmp_path / "live_ev"
    store = LocalEvidenceStore(root_dir=ev_root)

    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH, evidence_root_dir=ev_root)
    manager = ExecutionManager()
    register_playwright_engine(manager, engine)

    req = ExecutionRequest(
        test_run_id=run.test_run_id,
        project_id=project.project_id,
        target_base_url="https://authorized-app.example.com",
        configuration_snapshot={"browser_type": "chromium", "headless": True, "virtual_users": 1},
        tasks=[
            EngineTaskSpec(
                task_id="live-pw-task",
                workflow_id=uuid.uuid4(),
                persona_name="DBPersistUser",
                engine_type=EngineType.PLAYWRIGHT,
                virtual_users=1,
                steps=[
                    BrowserStepSpec(
                        step_id="nav",
                        step_order=1,
                        action=BrowserAction.NAVIGATE,
                        url="/",
                    ),
                    BrowserStepSpec(
                        step_id="shot",
                        step_order=2,
                        action=BrowserAction.SCREENSHOT,
                        screenshot=BrowserScreenshotConfig(enabled=True, image_format="png"),
                    ),
                    BrowserStepSpec(
                        step_id="dom",
                        step_order=3,
                        action=BrowserAction.DOM_SNAPSHOT,
                        dom_snapshot=DomSnapshotConfig(max_depth=10),
                    ),
                ],
            )
        ],
    )
    exec_res = manager.execute(req)

    assert exec_res.overall_status == ExecutionStatus.COMPLETED
    persisted = EvidenceService.persist_execution_result(
        api_db_session,
        execution_result=exec_res,
        evidence_store=store,
        execution_request=req,
        current_user=user,
    )
    assert len(persisted) == 2
    assert {p.evidence_type for p in persisted} == {"screenshot", "dom_snapshot"}

    for item in persisted:
        _, content = EvidenceService.retrieve_artifact_bytes(
            api_db_session,
            evidence_id=item.evidence_id,
            current_user=user,
            evidence_store=store,
        )
        assert len(content) == item.file_size_bytes


# ---------------------------------------------------------------------------
# Failure Handling & Orphan Reconciliation Tests
# ---------------------------------------------------------------------------


def test_missing_artifact_and_atomic_batch_rejection(api_db_session: Session, tmp_path: Path):
    user, _, run = _seed_user_project_and_run(api_db_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_missing")

    valid_ref = _make_screenshot_ref(store, run.test_run_id, step_order=1)
    ghost_ref = EvidenceRef(
        evidence_id=str(uuid.uuid4()),
        evidence_type=EvidenceType.DOM_SNAPSHOT,
        storage_path=f"run-{run.test_run_id}/dom_snapshot_s0002_missing000001.json",
        content_type="application/json",
        step_id="step-2",
        file_size_bytes=42,
    )

    with pytest.raises(ValidationDomainError) as exc_info:
        EvidenceService.persist_engine_result(
            api_db_session,
            test_run_id=run.test_run_id,
            engine_result=EngineExecutionResult(
                engine_type=EngineType.PLAYWRIGHT,
                status=ExecutionStatus.COMPLETED,
                evidence=[valid_ref, ghost_ref],
            ),
            evidence_store=store,
            current_user=user,
        )
    assert exc_info.value.code == "EVIDENCE_ARTIFACT_MISSING"
    # Atomic guarantee: valid_ref must NOT have been committed when ghost_ref failed validation
    assert EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id) == []


def test_database_rollback_and_unavailable_handling(api_db_session: Session, tmp_path: Path, monkeypatch):
    user, _, run = _seed_user_project_and_run(api_db_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_db_err")
    ss_ref = _make_screenshot_ref(store, run.test_run_id, step_order=1)

    # 1. Generic SQLAlchemyError -> rollback, explicit error, 0 DB rows
    def _fail_commit():
        raise SQLAlchemyError("simulated flush/commit error")

    monkeypatch.setattr(api_db_session, "commit", _fail_commit)
    with pytest.raises(AppError) as err_info:
        EvidenceService.persist_evidence_ref(
            api_db_session,
            test_run_id=run.test_run_id,
            evidence_ref=ss_ref,
            evidence_store=store,
            current_user=user,
        )
    assert err_info.value.code == "EVIDENCE_PERSISTENCE_FAILED"
    assert EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id) == []

    # 2. OperationalError (database down/unavailable) -> ServiceUnavailableError, 0 DB rows
    def _fail_unavailable():
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(api_db_session, "commit", _fail_unavailable)
    with pytest.raises(ServiceUnavailableError) as unavail_info:
        EvidenceService.persist_evidence_ref(
            api_db_session,
            test_run_id=run.test_run_id,
            evidence_ref=ss_ref,
            evidence_store=store,
            current_user=user,
        )
    assert unavail_info.value.code == "DATABASE_UNAVAILABLE"
    assert EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id) == []


def test_orphaned_artifact_detection_and_cleanup(api_db_session: Session, tmp_path: Path, monkeypatch):
    user, _, run = _seed_user_project_and_run(api_db_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_orphan")

    persisted_ref = _make_screenshot_ref(store, run.test_run_id, step_order=1)
    EvidenceService.persist_evidence_ref(
        api_db_session,
        test_run_id=run.test_run_id,
        evidence_ref=persisted_ref,
        evidence_store=store,
        current_user=user,
    )

    # Second artifact stored before a simulated DB failure -> becomes an orphan on disk
    orphan_ref = _make_dom_ref(store, run.test_run_id, step_order=2)
    orig_commit = api_db_session.commit
    monkeypatch.setattr(api_db_session, "commit", lambda: (_ for _ in ()).throw(OperationalError("stmt", {}, Exception("down"))))
    with pytest.raises(ServiceUnavailableError):
        EvidenceService.persist_evidence_ref(
            api_db_session,
            test_run_id=run.test_run_id,
            evidence_ref=orphan_ref,
            evidence_store=store,
            current_user=user,
        )
    monkeypatch.setattr(api_db_session, "commit", orig_commit)

    dry = EvidenceService.cleanup_orphaned_artifacts(
        api_db_session,
        test_run_id=run.test_run_id,
        evidence_store=store,
        current_user=user,
        dry_run=True,
    )
    assert dry.orphaned_storage_paths == [orphan_ref.storage_path]
    assert dry.deleted_storage_paths == []
    assert store.verify_artifact(orphan_ref.storage_path) > 0

    cleaned = EvidenceService.cleanup_orphaned_artifacts(
        api_db_session,
        test_run_id=run.test_run_id,
        evidence_store=store,
        current_user=user,
        dry_run=False,
    )
    assert cleaned.orphaned_storage_paths == [orphan_ref.storage_path]
    assert cleaned.deleted_storage_paths == [orphan_ref.storage_path]
    # Persisted artifact must remain intact on disk and in DB
    assert store.verify_artifact(persisted_ref.storage_path) == persisted_ref.file_size_bytes
    assert len(EvidenceRepository.list_all_by_run(api_db_session, run.test_run_id)) == 1


def test_worker_crash_and_cancelled_run_behavior(api_db_session: Session, tmp_path: Path):
    user, _, cancelled_run = _seed_user_project_and_run(api_db_session, run_status="cancelled")
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_cancel")
    orphan_ref = _make_screenshot_ref(store, cancelled_run.test_run_id, step_order=1)

    with pytest.raises(ConflictError) as exc_info:
        EvidenceService.persist_evidence_ref(
            api_db_session,
            test_run_id=cancelled_run.test_run_id,
            evidence_ref=orphan_ref,
            evidence_store=store,
            current_user=user,
        )
    assert exc_info.value.code == "TEST_RUN_CANCELLED"
    assert EvidenceRepository.list_all_by_run(api_db_session, cancelled_run.test_run_id) == []

    # Active run cancelled during worker execution returns CANCELLED with 0 evidence persisted
    user2, project2, active_run = _seed_user_project_and_run(api_db_session, run_status="running")
    cancelled_result = EngineExecutionResult(
        engine_type=EngineType.PLAYWRIGHT,
        status=ExecutionStatus.CANCELLED,
        evidence=[],
    )
    assert (
        EvidenceService.persist_engine_result(
            api_db_session,
            test_run_id=active_run.test_run_id,
            engine_result=cancelled_result,
            evidence_store=store,
            current_user=user2,
        )
        == []
    )
    assert EvidenceRepository.list_all_by_run(api_db_session, active_run.test_run_id) == []

    # Worker crash produces PLAYWRIGHT_WORKER_CRASHED and 0 DB evidence rows
    crash_worker = tmp_path / "crash_worker.py"
    crash_worker.write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
    engine = PlaywrightExecutionEngine(worker_entrypoint=crash_worker, evidence_root_dir=store.root_dir)
    manager = ExecutionManager()
    register_playwright_engine(manager, engine)
    res = manager.execute(
        ExecutionRequest(
            test_run_id=active_run.test_run_id,
            project_id=project2.project_id,
            target_base_url="https://authorized-app.example",
            configuration_snapshot={"browser_type": "chromium", "headless": True},
            tasks=[
                EngineTaskSpec(
                    task_id="crash-task",
                    workflow_id=uuid.uuid4(),
                    engine_type=EngineType.PLAYWRIGHT,
                    steps=[BrowserStepSpec(step_order=1, action=BrowserAction.SCREENSHOT)],
                )
            ],
        )
    )
    assert res.overall_status == ExecutionStatus.FAILED
    assert (
        EvidenceService.persist_execution_result(
            api_db_session,
            execution_result=res,
            evidence_store=store,
            current_user=user2,
        )
        == []
    )
    assert EvidenceRepository.list_all_by_run(api_db_session, active_run.test_run_id) == []


# ---------------------------------------------------------------------------
# Security & Ownership Tests
# ---------------------------------------------------------------------------


def test_cross_user_evidence_access_and_rbac_rejected(api_db_session: Session, tmp_path: Path):
    owner, _, run = _seed_user_project_and_run(api_db_session, role="developer")
    other_user, _, _ = _seed_user_project_and_run(api_db_session, role="developer")
    viewer_user = User(
        username="viewer_ro",
        email=f"viewer_{uuid.uuid4().hex[:6]}@testpilot.ai",
        password_hash="hash",
        role="viewer",
    )
    api_db_session.add(viewer_user)
    api_db_session.commit()

    store = LocalEvidenceStore(root_dir=tmp_path / "ev_rbac")
    res_row = TestResult(test_run_id=run.test_run_id, test_name="Check", status="passed")
    api_db_session.add(res_row)
    api_db_session.commit()

    ss_ref = _make_screenshot_ref(store, run.test_run_id, step_order=1)
    persisted = EvidenceService.persist_evidence_ref(
        api_db_session,
        test_run_id=run.test_run_id,
        evidence_ref=ss_ref,
        result_id=res_row.result_id,
        evidence_store=store,
        current_user=owner,
    )

    with pytest.raises(AuthorizationError):
        EvidenceService.get_evidence_or_403(
            api_db_session, evidence_id=persisted.evidence_id, current_user=other_user
        )
    with pytest.raises(AuthorizationError):
        EvidenceService.list_by_run(
            api_db_session, test_run_id=run.test_run_id, current_user=other_user
        )
    with pytest.raises(AuthorizationError):
        EvidenceService.list_by_result(
            api_db_session, result_id=res_row.result_id, current_user=other_user
        )
    with pytest.raises(AuthorizationError):
        EvidenceService.retrieve_artifact_bytes(
            api_db_session,
            evidence_id=persisted.evidence_id,
            current_user=other_user,
            evidence_store=store,
        )
    with pytest.raises(AuthorizationError):
        EvidenceService.persist_evidence_ref(
            api_db_session,
            test_run_id=run.test_run_id,
            evidence_ref=ss_ref,
            evidence_store=store,
            current_user=viewer_user,
        )


def test_path_validation_and_sensitive_metadata_redaction(api_db_session: Session, tmp_path: Path):
    user, _, run = _seed_user_project_and_run(api_db_session)
    _, _, other_run = _seed_user_project_and_run(api_db_session)
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_sec")

    # 1. Path traversal, absolute POSIX, Windows drive, and cross-run paths are rejected
    bad_paths = [
        "/etc/passwd",
        r"C:\Windows\System32\drivers\etc\hosts",
        f"run-{run.test_run_id}/../run-{other_run.test_run_id}/shot.png",
        f"run-{other_run.test_run_id}/screenshot_s0001_aaaaaaaaaaaa.png",
        f"run-{run.test_run_id}/./shot.png",
    ]
    for bad_path in bad_paths:
        # Bypass Pydantic field_validator with model_construct to verify EvidenceService boundary too
        untrusted_ref = EvidenceRef.model_construct(
            evidence_id=str(uuid.uuid4()),
            evidence_type=EvidenceType.SCREENSHOT,
            storage_path=bad_path,
            content_type="image/png",
            captured_at=datetime.now(timezone.utc),
            metadata={},
        )
        with pytest.raises(ValidationDomainError) as exc_info:
            EvidenceService.persist_evidence_ref(
                api_db_session,
                test_run_id=run.test_run_id,
                evidence_ref=untrusted_ref,
                evidence_store=store,
                current_user=user,
            )
        assert exc_info.value.code == "INVALID_EVIDENCE_PATH"

    # Also verify retrieval blocks a tampered DB storage_path
    tampered_id = uuid.uuid4()
    api_db_session.add(
        Evidence(
            evidence_id=tampered_id,
            test_run_id=run.test_run_id,
            evidence_type="screenshot",
            storage_path="/abs/forbidden/path.png",
            content_type="image/png",
        )
    )
    api_db_session.commit()
    with pytest.raises(ValidationDomainError):
        EvidenceService.retrieve_artifact_bytes(
            api_db_session,
            evidence_id=tampered_id,
            current_user=user,
            evidence_store=store,
        )

    # 2. Sensitive metadata & local root_dir never leak into PostgreSQL or EvidenceOut
    stored = store.save_artifact(
        test_run_id=run.test_run_id,
        artifact_kind="dom_snapshot",
        step_order=3,
        content=b'{"schema":"testpilot.dom_snapshot.v1","empty":false}',
        extension="json",
        content_type="application/json",
    )
    secret_ref = EvidenceRef(
        evidence_id=stored.evidence_id,
        evidence_type=EvidenceType.DOM_SNAPSHOT,
        storage_path=stored.storage_path,
        content_type="application/json",
        step_id="step-3",
        file_size_bytes=stored.file_size_bytes,
        metadata={
            "cookie": "session=super_secret_cookie",
            "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.payload1234.sig9",
            "password": "my_secret_pw_777",
            "headers": {"Authorization": "Bearer secret_hdr"},
            "abs_path": str(store.root_dir / stored.storage_path),
            "note": f"captured at {store.root_dir} with Bearer topsecret_inline_token",
            "safe_flag": True,
        },
    )
    persisted = EvidenceService.persist_evidence_ref(
        api_db_session,
        test_run_id=run.test_run_id,
        evidence_ref=secret_ref,
        evidence_store=store,
        current_user=user,
        extra_secrets=["topsecret_inline_token"],
    )
    dumped = str(persisted.model_dump())
    assert "super_secret_cookie" not in dumped
    assert "eyJhbGciOiJIUzI1NiJ9" not in dumped
    assert "my_secret_pw_777" not in dumped
    assert "secret_hdr" not in dumped
    assert "topsecret_inline_token" not in dumped
    assert str(store.root_dir) not in dumped
    assert persisted.evidence_metadata["cookie"] == "[REDACTED]"
    assert persisted.evidence_metadata["authorization"] == "[REDACTED]"
    assert persisted.evidence_metadata["password"] == "[REDACTED]"
    assert persisted.evidence_metadata["headers"] == "[REDACTED]"
    assert "abs_path" not in persisted.evidence_metadata
    assert persisted.evidence_metadata["safe_flag"] is True
    assert not Path(persisted.storage_path).is_absolute()
