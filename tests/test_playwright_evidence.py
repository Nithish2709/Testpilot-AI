"""Focused tests for Phase 3.5 Browser Screenshot and Sanitized DOM Evidence Capture."""

import json
import os
from pathlib import Path
import uuid
import pytest
from pydantic import ValidationError
from app.execution import (
    BrowserAction,
    BrowserScreenshotConfig,
    BrowserStepSpec,
    BrowserType,
    DomSnapshotConfig,
    EngineExecutionFailedError,
    EngineTaskSpec,
    EngineType,
    EvidencePathError,
    EvidenceRef,
    EvidenceSizeLimitError,
    EvidenceStorageError,
    EvidenceType,
    ExecutionManager,
    ExecutionRequest,
    ExecutionStatus,
    LocalEvidenceStore,
    LocatorStrategy,
    PlaywrightExecutionEngine,
    StepStatus,
    TextMatchMode,
    register_playwright_engine,
)
from app.execution.playwright_worker import _capture_dom_snapshot_evidence, _capture_screenshot_evidence

HARNESS_PATH = Path(__file__).resolve().with_name("playwright_test_harness.py")


def _chromium_available() -> bool:
    return PlaywrightExecutionEngine().health_check(BrowserType.CHROMIUM).available


# ---------------------------------------------------------------------------
# Controlled Evidence Storage unit tests
# ---------------------------------------------------------------------------


def test_local_evidence_store_isolation_generated_names_traversal_and_cleanup(tmp_path: Path, monkeypatch):
    """Verify run-specific dirs, internal filenames, traversal blocking, no overwrites, and temp cleanup."""
    store = LocalEvidenceStore(root_dir=tmp_path)
    run_a = uuid.uuid4()
    run_b = uuid.uuid4()

    art_a1 = store.save_artifact(
        test_run_id=run_a,
        artifact_kind="screenshot",
        step_order=1,
        content=b"\x89PNG\r\n\x1a\npayload-a1",
        extension="png",
        content_type="image/png",
    )
    art_a2 = store.save_artifact(
        test_run_id=run_a,
        artifact_kind="screenshot",
        step_order=1,
        content=b"\x89PNG\r\n\x1a\npayload-a2",
        extension="png",
        content_type="image/png",
    )
    art_b = store.save_artifact(
        test_run_id=run_b,
        artifact_kind="dom_snapshot",
        step_order=2,
        content=b'{"schema":"testpilot.dom_snapshot.v1"}',
        extension="json",
        content_type="application/json",
    )

    assert art_a1.storage_path != art_a2.storage_path
    assert art_a1.storage_path.startswith(f"run-{run_a}/screenshot_s0001_")
    assert art_b.storage_path.startswith(f"run-{run_b}/dom_snapshot_s0002_")
    assert not os.path.isabs(art_a1.storage_path)
    assert store.read_artifact(art_a1.storage_path) == b"\x89PNG\r\n\x1a\npayload-a1"
    assert store.read_artifact(art_a2.storage_path) == b"\x89PNG\r\n\x1a\npayload-a2"

    # Reject path traversal and external paths
    for bad_path in (
        "../outside.png",
        f"run-{run_a}/../../secret.txt",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "run-123/bad\x00.png",
    ):
        with pytest.raises(EvidencePathError):
            store.resolve_safe_path(bad_path)

    with pytest.raises(ValidationError):
        EvidenceRef(evidence_type=EvidenceType.SCREENSHOT, storage_path="../escape.png")

    # Enforce size limits cleanly without leaving files on disk
    with pytest.raises(EvidenceSizeLimitError):
        store.save_artifact(
            test_run_id=run_a,
            artifact_kind="screenshot",
            step_order=3,
            content=b"X" * 2048,
            extension="png",
            content_type="image/png",
            max_bytes=512,
        )

    # Atomic write failure cleans up .tmp_* incomplete artifact
    def _failing_replace(src, dst):
        raise OSError("Simulated atomic rename failure")

    monkeypatch.setattr(os, "replace", _failing_replace)
    with pytest.raises(OSError):
        store.save_artifact(
            test_run_id=run_a,
            artifact_kind="screenshot",
            step_order=4,
            content=b"\x89PNG\r\n\x1a\nincomplete",
            extension="png",
            content_type="image/png",
        )
    run_a_dir = tmp_path / f"run-{run_a}"
    leftover_tmps = [p.name for p in run_a_dir.iterdir() if p.name.startswith(".tmp_")]
    assert leftover_tmps == []

    # Missing/deleted artifact raises EvidenceStorageError on verification
    store.resolve_safe_path(art_a1.storage_path).unlink()
    with pytest.raises(EvidenceStorageError):
        store.verify_artifact(art_a1.storage_path)


def test_browser_evidence_contract_validation():
    """Verify BrowserScreenshotConfig and DomSnapshotConfig validation and field scoping."""
    with pytest.raises(ValidationError):
        BrowserScreenshotConfig(image_format="png", quality=80)  # quality invalid for PNG

    with pytest.raises(ValidationError):
        BrowserScreenshotConfig(name="../traversal")

    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.CLICK,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#btn",
            dom_snapshot=DomSnapshotConfig(),
        )

    with pytest.raises(ValidationError):
        BrowserStepSpec(
            step_order=1,
            action=BrowserAction.DOM_SNAPSHOT,
            locator_strategy=LocatorStrategy.CSS,
            locator_value="#btn",
        )


def test_screenshot_and_dom_snapshot_failure_and_empty_unavailable_handling(tmp_path: Path):
    """Verify closed/unnavigated page errors and empty-body DOM snapshot handling without false artifacts."""
    store = LocalEvidenceStore(root_dir=tmp_path)

    class _ClosedPage:
        url = "https://authorized-app.example.com/workspace"

        def is_closed(self):
            return True

    with pytest.raises(RuntimeError):
        _capture_screenshot_evidence(
            page=_ClosedPage(),
            evidence_store=store,
            test_run_id=str(uuid.uuid4()),
            task_id="t1",
            step={"step_id": "s1", "step_order": 1},
            test_name="shot",
            step_timeout_ms=1000,
            max_screenshot_bytes=1024 * 1024,
        )

    class _BlankPage:
        url = "about:blank"

        def is_closed(self):
            return False

    with pytest.raises(ValueError):
        _capture_dom_snapshot_evidence(
            page=_BlankPage(),
            evidence_store=store,
            test_run_id=str(uuid.uuid4()),
            task_id="t1",
            step={"step_id": "s2", "step_order": 2},
            test_name="dom",
            step_timeout_ms=1000,
            max_dom_snapshot_bytes=1024 * 1024,
        )


def test_parent_rejects_missing_or_tampered_evidence_artifact(tmp_path: Path):
    """Parent verify_artifact check must reject worker JSON pointing to missing/unreadable artifact."""
    fake_worker = tmp_path / "missing_evidence_worker.py"
    fake_worker.write_text(
        """
import argparse, json
from datetime import datetime, timezone
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--input", required=True)
p.add_argument("--output", required=True)
p.add_argument("--stop-flag", required=True)
args = p.parse_args()
plan = json.loads(Path(args.input).read_text(encoding="utf-8"))
now = datetime.now(timezone.utc).isoformat()
Path(args.output).write_text(json.dumps({
    "success": True,
    "status": "completed",
    "started_at": now,
    "completed_at": now,
    "step_outcomes": [],
    "metrics": [],
    "evidence": [{
        "evidence_id": "ev-missing",
        "evidence_type": "screenshot",
        "storage_path": f"run-{plan['test_run_id']}/does_not_exist.png",
        "content_type": "image/png",
        "file_size_bytes": 123,
    }],
    "metadata": {"runtime_ready": True},
}), encoding="utf-8")
""",
        encoding="utf-8",
    )

    engine = PlaywrightExecutionEngine(
        worker_entrypoint=fake_worker,
        evidence_root_dir=tmp_path / "ev_root",
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        steps=[BrowserStepSpec(step_order=1, action=BrowserAction.SCREENSHOT)],
    )
    with pytest.raises(EngineExecutionFailedError) as exc_info:
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[task],
            configuration_snapshot={"browser_type": "chromium"},
        )
    assert exc_info.value.error_code == "EVIDENCE_VERIFICATION_FAILED"


# ---------------------------------------------------------------------------
# Live offline Chromium screenshot & DOM snapshot integration tests
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_real_chromium_viewport_fullpage_screenshots_and_dom_redaction(tmp_path: Path, caplog):
    """Capture viewport PNG, full-page JPEG, and sanitized DOM snapshot in real Chromium without leaking secrets."""
    ev_root = tmp_path / "evidence"
    store = LocalEvidenceStore(root_dir=ev_root)
    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH, evidence_root_dir=ev_root)
    manager = ExecutionManager()
    register_playwright_engine(manager, engine)

    secret_email = "private-login@example.com"
    run_id = uuid.uuid4()
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        persona_name="EvidenceUser",
        virtual_users=1,
        steps=[
            BrowserStepSpec(step_id="ev-nav", step_order=1, action=BrowserAction.NAVIGATE, url="/workspace"),
            BrowserStepSpec(
                step_id="ev-fill",
                step_order=2,
                action=BrowserAction.FILL,
                locator_strategy=LocatorStrategy.LABEL,
                locator_value="Work Email",
                input_value=secret_email,
            ),
            BrowserStepSpec(
                step_id="ev-shot-viewport",
                step_order=3,
                action=BrowserAction.SCREENSHOT,
                screenshot=BrowserScreenshotConfig(
                    enabled=True,
                    full_page=False,
                    image_format="png",
                    name="custom-user-label",
                ),
            ),
            BrowserStepSpec(
                step_id="ev-shot-full",
                step_order=4,
                action=BrowserAction.SCREENSHOT,
                screenshot=BrowserScreenshotConfig(
                    enabled=True,
                    full_page=True,
                    image_format="jpeg",
                    quality=75,
                    mask_selectors=["[data-testid='sensitive-box']"],
                ),
            ),
            BrowserStepSpec(
                step_id="ev-dom",
                step_order=5,
                action=BrowserAction.DOM_SNAPSHOT,
                dom_snapshot=DomSnapshotConfig(
                    sensitive_selectors=["[data-testid='sensitive-box']"],
                    sensitive_patterns=["Interactive Offline Mode"],
                ),
            ),
            BrowserStepSpec(
                step_id="ev-assert-title",
                step_order=6,
                action=BrowserAction.ASSERT_TEXT,
                locator_strategy=LocatorStrategy.CSS,
                locator_value="#page-title",
                expected_value="Offline Workspace",
                match_mode=TextMatchMode.EXACT,
            ),
        ],
    )

    req = ExecutionRequest(
        test_run_id=run_id,
        project_id=uuid.uuid4(),
        target_base_url="https://authorized-app.example.com",
        configuration_snapshot={"virtual_users": 1, "browser_type": "chromium"},
        tasks=[task],
    )
    agg = manager.execute(req)
    assert agg.overall_status == ExecutionStatus.COMPLETED
    pw_res = agg.engine_results[EngineType.PLAYWRIGHT]
    assert pw_res.status == ExecutionStatus.COMPLETED
    assert len(pw_res.evidence) == 3

    # Verify viewport PNG screenshot reference & file bytes
    vp_ref = pw_res.evidence[0]
    assert vp_ref.evidence_type == EvidenceType.SCREENSHOT
    assert vp_ref.step_id == "ev-shot-viewport"
    assert vp_ref.content_type == "image/png"
    assert vp_ref.storage_path.startswith(f"run-{run_id}/screenshot_s0003_")
    assert "custom-user-label" not in vp_ref.storage_path
    assert vp_ref.metadata["label"] == "custom-user-label"
    assert str(ev_root) not in vp_ref.storage_path
    vp_bytes = store.read_artifact(vp_ref.storage_path)
    assert vp_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert len(vp_bytes) == vp_ref.file_size_bytes

    # Verify full-page JPEG screenshot reference & file bytes
    fp_ref = pw_res.evidence[1]
    assert fp_ref.evidence_type == EvidenceType.SCREENSHOT
    assert fp_ref.step_id == "ev-shot-full"
    assert fp_ref.content_type == "image/jpeg"
    assert fp_ref.storage_path.endswith(".jpeg")
    fp_bytes = store.read_artifact(fp_ref.storage_path)
    assert fp_bytes.startswith(b"\xff\xd8")

    # Verify sanitized DOM snapshot JSON & secret/password/token redaction
    dom_ref = pw_res.evidence[2]
    assert dom_ref.evidence_type == EvidenceType.DOM_SNAPSHOT
    assert dom_ref.step_id == "ev-dom"
    assert dom_ref.content_type == "application/json"
    dom_doc = json.loads(store.read_artifact(dom_ref.storage_path).decode("utf-8"))
    assert dom_doc["schema"] == "testpilot.dom_snapshot.v1"
    assert dom_doc["test_run_id"] == str(run_id)
    assert dom_doc["step_id"] == "ev-dom"
    assert dom_doc["empty"] is False
    assert dom_doc["redacted_fields_count"] >= 3
    tree = dom_doc["accessibility_tree"]
    assert "Offline Workspace" in tree
    assert "Save Preferences" in tree
    assert "pw_field_secret_888" not in tree
    assert "tok_live_SuperSensitive999" not in tree
    assert secret_email not in tree
    assert "Interactive Offline Mode" not in tree
    assert "[REDACTED]" in tree

    # Step-level evidence links remain aligned with exact workflow steps
    outcomes_by_step = {o.step_id: o for o in pw_res.step_outcomes}
    assert outcomes_by_step["ev-shot-viewport"].evidence[0].evidence_id == vp_ref.evidence_id
    assert outcomes_by_step["ev-shot-full"].evidence[0].evidence_id == fp_ref.evidence_id
    assert outcomes_by_step["ev-dom"].evidence[0].evidence_id == dom_ref.evidence_id
    assert pw_res.metadata["evidence_count"] == 3
    assert pw_res.metadata["evidence_capture_implemented"] is True

    # Ensure sensitive strings never appear in execution results or logs
    dumped = str(agg.model_dump())
    assert secret_email not in dumped
    assert "pw_field_secret_888" not in dumped
    assert "tok_live_SuperSensitive999" not in dumped
    assert secret_email not in caplog.text


@pytest.mark.skipif(not _chromium_available(), reason="Chromium browser binary not installed locally.")
def test_real_chromium_evidence_size_limits_and_empty_page_snapshot(tmp_path: Path):
    """Verify screenshot/DOM size limit rejections and empty-body DOM snapshot metadata."""
    ev_root = tmp_path / "evidence_limits"
    store = LocalEvidenceStore(root_dir=ev_root)
    engine = PlaywrightExecutionEngine(worker_entrypoint=HARNESS_PATH, evidence_root_dir=ev_root)

    run_id = uuid.uuid4()
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=1,
        steps=[
            BrowserStepSpec(step_id="lim-nav", step_order=1, action=BrowserAction.NAVIGATE, url="/empty"),
            BrowserStepSpec(step_id="lim-dom-ok", step_order=2, action=BrowserAction.DOM_SNAPSHOT),
            BrowserStepSpec(
                step_id="lim-shot-too-big",
                step_order=3,
                action=BrowserAction.SCREENSHOT,
                screenshot=BrowserScreenshotConfig(image_format="png"),
            ),
        ],
    )

    res = engine.execute(
        test_run_id=run_id,
        target_base_url="https://authorized-app.example.com",
        tasks=[task],
        configuration_snapshot={
            "browser_type": "chromium",
            "max_screenshot_bytes": 128,  # smaller than real PNG screenshot
            "max_dom_snapshot_bytes": 64 * 1024,
            "failure_policy": "continue_on_failure",
        },
    )

    assert res.status == ExecutionStatus.PARTIAL
    assert [(o.step_id, o.status) for o in res.step_outcomes] == [
        ("lim-nav", StepStatus.PASSED),
        ("lim-dom-ok", StepStatus.PASSED),
        ("lim-shot-too-big", StepStatus.FAILED),
    ]
    assert "exceeds maximum limit" in (res.step_outcomes[2].error_message or "")
    assert res.step_outcomes[2].evidence == []

    # Empty navigated page DOM snapshot succeeded cleanly with empty=True
    assert len(res.evidence) == 1
    empty_dom = json.loads(store.read_artifact(res.evidence[0].storage_path).decode("utf-8"))
    assert empty_dom["empty"] is True
    assert empty_dom["url_path"] == "/empty"

    # Also confirm DOM size limit fails cleanly when exceeded
    run_id_2 = uuid.uuid4()
    dom_limit_task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        virtual_users=1,
        steps=[
            BrowserStepSpec(step_id="dl-nav", step_order=1, action=BrowserAction.NAVIGATE, url="/workspace"),
            BrowserStepSpec(step_id="dl-dom", step_order=2, action=BrowserAction.DOM_SNAPSHOT),
        ],
    )
    res_dom_fail = engine.execute(
        test_run_id=run_id_2,
        target_base_url="https://authorized-app.example.com",
        tasks=[dom_limit_task],
        configuration_snapshot={"browser_type": "chromium", "max_dom_snapshot_bytes": 100},
    )
    assert res_dom_fail.status == ExecutionStatus.PARTIAL
    assert res_dom_fail.step_outcomes[1].status == StepStatus.FAILED
    assert "exceeds maximum limit" in (res_dom_fail.step_outcomes[1].error_message or "")
    assert res_dom_fail.evidence == []


def test_worker_crash_during_evidence_step_produces_no_false_references(tmp_path: Path):
    """Worker crash during execution raises PLAYWRIGHT_WORKER_CRASHED and produces zero evidence."""
    crash_worker = tmp_path / "crash_ev_worker.py"
    crash_worker.write_text("import os\nos._exit(139)\n", encoding="utf-8")

    engine = PlaywrightExecutionEngine(
        worker_entrypoint=crash_worker,
        evidence_root_dir=tmp_path / "ev",
        browser_binary_checker=lambda _: {"chromium": True, "firefox": False, "webkit": False},
    )
    task = EngineTaskSpec(
        workflow_id=uuid.uuid4(),
        engine_type=EngineType.PLAYWRIGHT,
        steps=[BrowserStepSpec(step_order=1, action=BrowserAction.SCREENSHOT)],
    )
    with pytest.raises(EngineExecutionFailedError) as exc_info:
        engine.execute(
            test_run_id=uuid.uuid4(),
            target_base_url="https://authorized-app.example.com",
            tasks=[task],
            configuration_snapshot={"browser_type": "chromium"},
        )
    assert exc_info.value.error_code == "PLAYWRIGHT_WORKER_CRASHED"
