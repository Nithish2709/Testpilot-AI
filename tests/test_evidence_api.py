"""Focused Phase 3.8 REST API integration tests for secure evidence retrieval endpoints."""

from datetime import datetime, timezone
import json
from pathlib import Path
import uuid
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.deps import get_evidence_store
from app.execution import (
    EvidenceRef,
    EvidenceType,
    LocalEvidenceStore,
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
from app.services.evidence_service import EvidenceService

TestConfiguration.__test__ = False
TestResult.__test__ = False
TestRun.__test__ = False


def _register_and_login(
    client: TestClient,
    username: str,
    email: str,
    password: str = "StrongPass123!",
):
    reg = client.post(
        "/api/v1/auth/register",
        json={"username": username, "email": email, "password": password},
    )
    assert reg.status_code == 201
    login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    data = login.json()["data"]
    return data["access_token"], uuid.UUID(data["user"]["user_id"])


def _seed_run_for_user(db: Session, user_id: uuid.UUID, tag: str = "ev") -> TestRun:
    app = Application(
        owner_id=user_id,
        application_name=f"App {tag}",
        application_url="https://authorized-app.example.com",
        application_type="web",
    )
    db.add(app)
    db.flush()

    proj = Project(
        user_id=user_id,
        application_id=app.application_id,
        project_name=f"Project {tag}",
    )
    db.add(proj)
    db.flush()

    cfg = TestConfiguration(
        project_id=proj.project_id,
        config_name=f"Cfg {tag}",
        virtual_users=2,
        duration_seconds=30,
        test_type="functional",
        ramp_up_seconds=0,
    )
    db.add(cfg)
    db.flush()

    run = TestRun(
        project_id=proj.project_id,
        config_id=cfg.config_id,
        configuration_snapshot={"virtual_users": 2, "duration_seconds": 30},
        status="completed",
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def _store_and_persist_screenshot(
    db: Session,
    store: LocalEvidenceStore,
    owner: User,
    run_id: uuid.UUID,
    step_order: int = 1,
    image_format: str = "png",
):
    content = b"\x89PNG\r\n\x1a\nfake_png_bytes" if image_format == "png" else b"\xff\xd8\xff\xe0fake_jpg"
    mime = f"image/{image_format}"
    stored = store.save_artifact(
        test_run_id=run_id,
        artifact_kind="screenshot",
        step_order=step_order,
        content=content,
        extension=image_format,
        content_type=mime,
    )
    ref = EvidenceRef(
        evidence_id=stored.evidence_id,
        evidence_type=EvidenceType.SCREENSHOT,
        storage_path=stored.storage_path,
        content_type=mime,
        step_id=f"step-{step_order}",
        step_name=f"Step {step_order} Screenshot",
        file_size_bytes=stored.file_size_bytes,
        captured_at=stored.captured_at,
        metadata={
            "full_page": True,
            "abs_path": str(store.root_dir / stored.storage_path),
            "cookie": "secret_session_cookie",
        },
    )
    out = EvidenceService.persist_evidence_ref(
        db,
        test_run_id=run_id,
        evidence_ref=ref,
        evidence_store=store,
        current_user=owner,
    )
    return out, content


def _store_and_persist_dom_snapshot(
    db: Session,
    store: LocalEvidenceStore,
    owner: User,
    run_id: uuid.UUID,
    step_order: int = 2,
    include_rogue_secret: bool = False,
):
    doc = {
        "schema": "testpilot.dom_snapshot.v1",
        "test_run_id": str(run_id),
        "step_id": f"step-{step_order}",
        "empty": False,
        "redacted_fields_count": 1,
        "accessibility_tree": "- main:\n  - heading \"Workspace\"",
    }
    if include_rogue_secret:
        doc["cookies"] = "session=leaked_cookie_value"
        doc["local_storage"] = {"auth": "Bearer eyJhbGciOiJIUzI1NiJ9.rogue.sig"}
    raw = json.dumps(doc, indent=2).encode("utf-8")
    stored = store.save_artifact(
        test_run_id=run_id,
        artifact_kind="dom_snapshot",
        step_order=step_order,
        content=raw,
        extension="json",
        content_type="application/json",
    )
    ref = EvidenceRef(
        evidence_id=stored.evidence_id,
        evidence_type=EvidenceType.DOM_SNAPSHOT,
        storage_path=stored.storage_path,
        content_type="application/json",
        step_id=f"step-{step_order}",
        step_name=f"Step {step_order} DOM",
        file_size_bytes=stored.file_size_bytes,
        captured_at=stored.captured_at,
        metadata={"redacted_fields_count": 1, "snapshot_schema": "testpilot.dom_snapshot.v1"},
    )
    out = EvidenceService.persist_evidence_ref(
        db,
        test_run_id=run_id,
        evidence_ref=ref,
        evidence_store=store,
        current_user=owner,
    )
    return out, raw


# ---------------------------------------------------------------------------
# Functional Retrieval, Download & Pagination Tests
# ---------------------------------------------------------------------------


def test_api_list_metadata_and_download_screenshot_and_dom_snapshot(
    client: TestClient, api_db_session: Session, tmp_path: Path
):
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_api")
    client.app.dependency_overrides[get_evidence_store] = lambda: store

    token, user_id = _register_and_login(client, "ev_owner", "ev_owner@testpilot.ai")
    owner = api_db_session.get(User, user_id)
    assert owner is not None
    run = _seed_run_for_user(api_db_session, user_id, tag="list_dl")

    shot_out, shot_bytes = _store_and_persist_screenshot(
        api_db_session, store, owner, run.test_run_id, step_order=1, image_format="png"
    )
    dom_out, _ = _store_and_persist_dom_snapshot(
        api_db_session, store, owner, run.test_run_id, step_order=2, include_rogue_secret=True
    )

    headers = {"Authorization": f"Bearer {token}"}

    # 1. List evidence for authorized test run
    list_resp = client.get(f"/api/v1/test-runs/{run.test_run_id}/evidence", headers=headers)
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["success"] is True
    items = body["data"]["items"]
    assert len(items) == 2
    assert body["data"]["pagination"]["total_items"] == 2
    assert str(store.root_dir) not in list_resp.text
    assert "secret_session_cookie" not in list_resp.text

    # 2. Retrieve single evidence metadata
    meta_resp = client.get(f"/api/v1/evidence/{shot_out.evidence_id}", headers=headers)
    assert meta_resp.status_code == 200
    meta_data = meta_resp.json()["data"]
    assert meta_data["evidence_id"] == str(shot_out.evidence_id)
    assert meta_data["evidence_type"] == "screenshot"
    assert meta_data["step_id"] == "step-1"
    assert meta_data["content_type"] == "image/png"
    assert meta_data["file_size_bytes"] == len(shot_bytes)
    assert meta_data["captured_at"] is not None
    assert meta_data["evidence_metadata"]["cookie"] == "[REDACTED]"
    assert "abs_path" not in meta_data["evidence_metadata"]
    assert not Path(meta_data["storage_path"]).is_absolute()

    # 3. Download screenshot artifact (binary stream + safe headers)
    shot_dl = client.get(f"/api/v1/evidence/{shot_out.evidence_id}/content", headers=headers)
    assert shot_dl.status_code == 200
    assert shot_dl.content == shot_bytes
    assert shot_dl.headers["content-type"] == "image/png"
    assert shot_dl.headers["x-content-type-options"] == "nosniff"
    disp = shot_dl.headers["content-disposition"]
    assert disp.startswith('attachment; filename="screenshot_')
    assert disp.endswith('.png"')
    assert str(store.root_dir) not in disp

    # 4. Download DOM snapshot artifact (sanitized JSON)
    dom_dl = client.get(f"/api/v1/evidence/{dom_out.evidence_id}/content", headers=headers)
    assert dom_dl.status_code == 200
    assert dom_dl.headers["content-type"] == "application/json"
    dom_disp = dom_dl.headers["content-disposition"]
    assert dom_disp.startswith('attachment; filename="dom_snapshot_')
    assert dom_disp.endswith('.json"')
    dom_json = dom_dl.json()
    assert dom_json["schema"] == "testpilot.dom_snapshot.v1"
    assert dom_json["cookies"] == "[REDACTED]"
    assert dom_json["local_storage"] == "[REDACTED]"
    assert "leaked_cookie_value" not in dom_dl.text
    assert "rogue.sig" not in dom_dl.text


def test_api_evidence_pagination_and_type_filter(
    client: TestClient, api_db_session: Session, tmp_path: Path
):
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_page")
    client.app.dependency_overrides[get_evidence_store] = lambda: store

    token, user_id = _register_and_login(client, "ev_pager", "ev_pager@testpilot.ai")
    owner = api_db_session.get(User, user_id)
    assert owner is not None
    run = _seed_run_for_user(api_db_session, user_id, tag="page")

    for i in range(1, 5):
        _store_and_persist_screenshot(api_db_session, store, owner, run.test_run_id, step_order=i)
    _store_and_persist_dom_snapshot(api_db_session, store, owner, run.test_run_id, step_order=5)

    headers = {"Authorization": f"Bearer {token}"}
    page1 = client.get(
        f"/api/v1/test-runs/{run.test_run_id}/evidence?page=1&page_size=2&sort_by=created_at&sort_order=asc",
        headers=headers,
    )
    assert page1.status_code == 200
    p1_data = page1.json()["data"]
    assert p1_data["pagination"]["total_items"] == 5
    assert p1_data["pagination"]["total_pages"] == 3
    assert len(p1_data["items"]) == 2

    page3 = client.get(
        f"/api/v1/test-runs/{run.test_run_id}/evidence?page=3&page_size=2",
        headers=headers,
    )
    assert page3.status_code == 200
    assert len(page3.json()["data"]["items"]) == 1

    filtered = client.get(
        f"/api/v1/test-runs/{run.test_run_id}/evidence?evidence_type=dom_snapshot",
        headers=headers,
    )
    assert filtered.status_code == 200
    assert filtered.json()["data"]["pagination"]["total_items"] == 1
    assert filtered.json()["data"]["items"][0]["evidence_type"] == "dom_snapshot"


# ---------------------------------------------------------------------------
# Authorization, Non-Leaking Cross-User & Viewer Policy Tests
# ---------------------------------------------------------------------------


def test_api_evidence_auth_cross_user_viewer_and_admin_rbac(
    client: TestClient, api_db_session: Session, tmp_path: Path
):
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_auth")
    client.app.dependency_overrides[get_evidence_store] = lambda: store

    owner_token, owner_id = _register_and_login(client, "alice_ev", "alice_ev@testpilot.ai")
    other_token, _ = _register_and_login(client, "bob_ev", "bob_ev@testpilot.ai")
    admin_token, admin_id = _register_and_login(client, "admin_ev", "admin_ev@testpilot.ai")
    viewer_other_token, viewer_other_id = _register_and_login(
        client, "viewer_ev", "viewer_ev@testpilot.ai"
    )

    admin_user = api_db_session.get(User, admin_id)
    viewer_other = api_db_session.get(User, viewer_other_id)
    owner = api_db_session.get(User, owner_id)
    assert admin_user and viewer_other and owner
    admin_user.role = "admin"
    viewer_other.role = "viewer"
    api_db_session.commit()

    run = _seed_run_for_user(api_db_session, owner_id, tag="rbac")
    shot_out, _ = _store_and_persist_screenshot(api_db_session, store, owner, run.test_run_id)

    # 1. Unauthenticated requests rejected with 401
    assert client.get(f"/api/v1/test-runs/{run.test_run_id}/evidence").status_code == 401
    assert client.get(f"/api/v1/evidence/{shot_out.evidence_id}").status_code == 401
    assert client.get(f"/api/v1/evidence/{shot_out.evidence_id}/content").status_code == 401

    # 2. Cross-project user denied without leaking existence on /evidence/{id}
    other_headers = {"Authorization": f"Bearer {other_token}"}
    assert client.get(f"/api/v1/test-runs/{run.test_run_id}/evidence", headers=other_headers).status_code == 403

    cross_meta = client.get(f"/api/v1/evidence/{shot_out.evidence_id}", headers=other_headers)
    missing_meta = client.get(f"/api/v1/evidence/{uuid.uuid4()}", headers=other_headers)
    assert cross_meta.status_code == 404
    assert missing_meta.status_code == 404
    assert cross_meta.json()["error"] == missing_meta.json()["error"]

    cross_dl = client.get(f"/api/v1/evidence/{shot_out.evidence_id}/content", headers=other_headers)
    missing_dl = client.get(f"/api/v1/evidence/{uuid.uuid4()}/content", headers=other_headers)
    assert cross_dl.status_code == 404
    assert missing_dl.status_code == 404
    assert cross_dl.json()["error"] == missing_dl.json()["error"]

    # 3. Unrelated viewer denied; owning viewer permitted read-only access
    viewer_other_headers = {"Authorization": f"Bearer {viewer_other_token}"}
    assert client.get(f"/api/v1/test-runs/{run.test_run_id}/evidence", headers=viewer_other_headers).status_code == 403
    assert client.get(f"/api/v1/evidence/{shot_out.evidence_id}", headers=viewer_other_headers).status_code == 404

    # Downgrade owner to viewer (same ownership, read-only policy) -> GET endpoints succeed
    owner.role = "viewer"
    api_db_session.commit()
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    assert client.get(f"/api/v1/test-runs/{run.test_run_id}/evidence", headers=owner_headers).status_code == 200
    assert client.get(f"/api/v1/evidence/{shot_out.evidence_id}", headers=owner_headers).status_code == 200
    assert client.get(f"/api/v1/evidence/{shot_out.evidence_id}/content", headers=owner_headers).status_code == 200

    # 4. Admin permitted across runs
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    assert client.get(f"/api/v1/test-runs/{run.test_run_id}/evidence", headers=admin_headers).status_code == 200
    assert client.get(f"/api/v1/evidence/{shot_out.evidence_id}", headers=admin_headers).status_code == 200
    assert client.get(f"/api/v1/evidence/{shot_out.evidence_id}/content", headers=admin_headers).status_code == 200


# ---------------------------------------------------------------------------
# Missing Artifact, Path Traversal & Unsafe MIME Handling Tests
# ---------------------------------------------------------------------------


def test_api_missing_artifact_tampered_paths_and_safe_mime_fallback(
    client: TestClient, api_db_session: Session, tmp_path: Path
):
    store = LocalEvidenceStore(root_dir=tmp_path / "ev_paths")
    client.app.dependency_overrides[get_evidence_store] = lambda: store

    token, user_id = _register_and_login(client, "ev_sec_user", "ev_sec@testpilot.ai")
    owner = api_db_session.get(User, user_id)
    assert owner is not None
    run = _seed_run_for_user(api_db_session, user_id, tag="pathsec")
    other_run = _seed_run_for_user(api_db_session, user_id, tag="other")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Missing artifact in storage -> 404 EVIDENCE_ARTIFACT_MISSING (no host paths leaked)
    shot_out, _ = _store_and_persist_screenshot(api_db_session, store, owner, run.test_run_id, step_order=1)
    assert store.delete_artifact(shot_out.storage_path) is True
    missing_art = client.get(f"/api/v1/evidence/{shot_out.evidence_id}/content", headers=headers)
    assert missing_art.status_code == 404
    assert missing_art.json()["error"]["code"] == "EVIDENCE_ARTIFACT_MISSING"
    assert str(store.root_dir) not in missing_art.text

    # 2. Tampered storage paths (traversal, absolute, cross-run) rejected cleanly
    for bad_path in (
        "../outside.png",
        f"run-{run.test_run_id}/../run-{other_run.test_run_id}/shot.png",
        "/etc/passwd",
        r"C:\Windows\System32\drivers\etc\hosts",
        f"run-{other_run.test_run_id}/screenshot_s0001_aaaaaaaaaaaa.png",
    ):
        ev_id = uuid.uuid4()
        api_db_session.add(
            Evidence(
                evidence_id=ev_id,
                test_run_id=run.test_run_id,
                evidence_type="screenshot",
                storage_path=bad_path,
                content_type="image/png",
            )
        )
        api_db_session.commit()

        bad_dl = client.get(f"/api/v1/evidence/{ev_id}/content", headers=headers)
        assert bad_dl.status_code == 422
        assert bad_dl.json()["error"]["code"] == "INVALID_EVIDENCE_PATH"
        assert str(store.root_dir) not in bad_dl.text
        assert bad_path not in bad_dl.text

    # 3. Unsafe MIME type (e.g. text/html) falls back safely to PNG + attachment disposition
    stored_ok = store.save_artifact(
        test_run_id=run.test_run_id,
        artifact_kind="screenshot",
        step_order=9,
        content=b"\x89PNG\r\n\x1a\npngdata",
        extension="png",
        content_type="image/png",
    )
    xss_ev_id = uuid.uuid4()
    api_db_session.add(
        Evidence(
            evidence_id=xss_ev_id,
            test_run_id=run.test_run_id,
            evidence_type="screenshot",
            storage_path=stored_ok.storage_path,
            content_type="text/html",
            file_size_bytes=stored_ok.file_size_bytes,
        )
    )
    api_db_session.commit()

    safe_dl = client.get(f"/api/v1/evidence/{xss_ev_id}/content", headers=headers)
    assert safe_dl.status_code == 200
    assert safe_dl.headers["content-type"] == "image/png"
    assert safe_dl.headers["content-disposition"].endswith('.png"')
