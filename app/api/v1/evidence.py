"""Evidence metadata and artifact download endpoints."""

import json
import re
from typing import Literal, Optional
import uuid
from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.orm import Session
from app.api.deps import (
    check_idempotent_replay,
    enforce_rate_limit,
    get_current_user,
    get_db_session,
    get_evidence_store,
    get_idempotency_key,
    store_idempotent_result,
)
from app.core.exceptions import AuthorizationError, NotFoundError
from app.execution.evidence_store import EvidenceStore
from app.models import User
from app.schemas.common import ApiResponse, PaginatedData, PaginationMeta
from app.schemas.execution_reports import EvidenceDeleteOut, EvidenceOut
from app.services.evidence_service import EvidenceService, sanitize_evidence_metadata

router = APIRouter(tags=["Evidence"], dependencies=[Depends(enforce_rate_limit)])

_SAFE_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "application/json": ".json",
    "text/plain": ".txt",
    "application/octet-stream": ".bin",
}
_DEFAULT_MIME_BY_TYPE = {
    "screenshot": "image/png",
    "dom_snapshot": "application/json",
    "http_trace": "application/json",
    "metrics_dump": "application/json",
    "log_excerpt": "text/plain",
    "other": "application/octet-stream",
}
_SAFE_TOKEN_RE = re.compile(r"[^a-z0-9_-]+")


def _resolve_safe_media_type_and_filename(evidence: EvidenceOut) -> tuple[str, str]:
    raw_mime = (evidence.content_type or "").split(";")[0].strip().lower()
    if raw_mime in _SAFE_MIME_TO_EXT:
        media_type = raw_mime
    else:
        media_type = _DEFAULT_MIME_BY_TYPE.get(evidence.evidence_type, "application/octet-stream")
    ext = _SAFE_MIME_TO_EXT.get(media_type, ".bin")
    safe_kind = _SAFE_TOKEN_RE.sub("_", evidence.evidence_type.strip().lower()).strip("_") or "evidence"
    filename = f"{safe_kind}_{evidence.evidence_id.hex[:12]}{ext}"
    return media_type, filename


def _sanitize_dom_snapshot_bytes(payload: bytes) -> bytes:
    """Ensure served DOM snapshot JSON never leaks raw browser storage, cookies, or tokens."""
    try:
        decoded = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return payload
    if not isinstance(decoded, dict):
        return payload
    sanitized = sanitize_evidence_metadata(decoded)
    return json.dumps(sanitized, ensure_ascii=False, indent=2).encode("utf-8")


@router.get(
    "/test-runs/{test_run_id}/evidence",
    response_model=ApiResponse[PaginatedData[EvidenceOut]],
    summary="List persisted evidence metadata for an authorized test run",
)
def list_test_run_evidence(
    test_run_id: uuid.UUID,
    evidence_type: Optional[
        Literal["screenshot", "dom_snapshot", "http_trace", "log_excerpt", "metrics_dump", "other"]
    ] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    sort_by: Literal["created_at", "captured_at", "evidence_type"] = "created_at",
    sort_order: Literal["asc", "desc"] = "asc",
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    evidence_store: EvidenceStore = Depends(get_evidence_store),
):
    items, meta = EvidenceService.list_by_run(
        db,
        test_run_id=test_run_id,
        current_user=current_user,
        evidence_type=evidence_type,
        page=page,
        page_size=page_size,
        sort_by=sort_by,
        sort_order=sort_order,
        evidence_store=evidence_store,
    )
    return ApiResponse(
        message="Test run evidence retrieved successfully",
        data=PaginatedData(items=items, pagination=PaginationMeta(**meta)),
    )


@router.get(
    "/evidence/{evidence_id}",
    response_model=ApiResponse[EvidenceOut],
    summary="Retrieve persisted evidence metadata by ID without leaking cross-user existence",
)
def get_evidence_metadata(
    evidence_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    evidence_store: EvidenceStore = Depends(get_evidence_store),
):
    try:
        item = EvidenceService.get_evidence_or_403(
            db,
            evidence_id=evidence_id,
            current_user=current_user,
            evidence_store=evidence_store,
        )
    except AuthorizationError as exc:
        # Return identical 404 envelope so unauthorized callers cannot probe evidence UUID existence
        raise NotFoundError(
            code="EVIDENCE_NOT_FOUND",
            message="The requested evidence record does not exist.",
        ) from exc

    return ApiResponse(
        message="Evidence metadata retrieved successfully",
        data=item,
    )


@router.get(
    "/evidence/{evidence_id}/content",
    summary="Download a verified screenshot or sanitized DOM snapshot artifact",
    responses={
        200: {"content": {"image/png": {}, "image/jpeg": {}, "application/json": {}}},
    },
)
def download_evidence_content(
    evidence_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    evidence_store: EvidenceStore = Depends(get_evidence_store),
):
    try:
        evidence_out, payload = EvidenceService.retrieve_artifact_bytes(
            db,
            evidence_id=evidence_id,
            current_user=current_user,
            evidence_store=evidence_store,
        )
    except AuthorizationError as exc:
        # Avoid leaking whether another user's evidence_id exists
        raise NotFoundError(
            code="EVIDENCE_NOT_FOUND",
            message="The requested evidence record does not exist.",
        ) from exc

    if evidence_out.evidence_type == "dom_snapshot":
        payload = _sanitize_dom_snapshot_bytes(payload)

    media_type, filename = _resolve_safe_media_type_and_filename(evidence_out)
    return StreamingResponse(
        iter([payload]),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(payload)),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.delete(
    "/evidence/{evidence_id}",
    response_model=ApiResponse[EvidenceDeleteOut],
    summary="Safely delete an evidence metadata record and its stored artifact",
)
def delete_evidence(
    evidence_id: uuid.UUID,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
    evidence_store: EvidenceStore = Depends(get_evidence_store),
    idem_key: Optional[str] = Depends(get_idempotency_key),
):
    scope = f"{current_user.user_id}:DELETE:/evidence/{evidence_id}"
    cached = check_idempotent_replay(scope, idem_key)
    if cached:
        return JSONResponse(status_code=cached["status_code"], content=cached["body"])

    try:
        res = EvidenceService.delete_evidence(
            db,
            evidence_id=evidence_id,
            evidence_store=evidence_store,
            current_user=current_user,
        )
    except AuthorizationError as exc:
        if exc.code == "FORBIDDEN_PROJECT_ACCESS":
            raise NotFoundError(
                code="EVIDENCE_NOT_FOUND",
                message="The requested evidence record does not exist.",
            ) from exc
        raise

    out = EvidenceDeleteOut(
        evidence_id=res.evidence_id,
        deleted=res.deleted,
        artifact_deleted=res.artifact_deleted,
        artifact_existed=res.artifact_existed,
        orphan_pending_cleanup=res.orphan_pending_cleanup,
    )
    resp = ApiResponse(message="Evidence deleted successfully", data=out)
    store_idempotent_result(scope, idem_key, status.HTTP_200_OK, resp.model_dump(mode="json"))
    return resp
