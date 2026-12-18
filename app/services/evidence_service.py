"""Evidence persistence, retrieval, orphan reconciliation, and security service (Phase 3.6)."""

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, Dict, Iterable, List, Literal, Optional, Sequence, Tuple
import uuid
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from app.core.exceptions import (
    AppError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.core.logging import get_logger
from app.core.middleware import log_audit_event
from app.execution.contracts import (
    EngineExecutionResult,
    EvidenceRef,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStatus,
)
from app.execution.evidence_store import (
    EvidencePathError,
    EvidenceStorageError,
    EvidenceStore,
    LocalEvidenceStore,
)
from app.models import Defect, Evidence, TestResult, TestRun, User
from app.repositories.domain import EvidenceRepository, TestRunRepository
from app.schemas.execution_reports import EvidenceOut
from app.services.platform_service import TestRunService, ensure_writer

logger = get_logger("evidence_service")

_SENSITIVE_KEY_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "cookie",
    "authorization",
    "auth_header",
    "api_key",
    "apikey",
    "credential",
    "local_storage",
    "session_storage",
    "storage_state",
    "headers",
)
_PATH_EXPOSURE_KEYS = {
    "abs_path",
    "absolute_path",
    "host_path",
    "local_path",
    "filesystem_path",
    "full_path",
    "root_dir",
    "output_path",
    "worker_path",
}
_BEARER_OR_JWT_RE = re.compile(
    r"(Bearer\s+[A-Za-z0-9\-._~+/]+=*|Basic\s+[A-Za-z0-9+/=]+|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,})",
    re.IGNORECASE,
)
_URL_USERINFO_RE = re.compile(r"(https?://)([^/@\s:]+):([^/@\s]+)@")


@dataclass(frozen=True)
class EvidenceReconciliationReport:
    """Result of comparing EvidenceStore artifacts for a run against PostgreSQL rows."""

    test_run_id: uuid.UUID
    orphaned_storage_paths: List[str]
    broken_db_evidence_ids: List[uuid.UUID]
    deleted_storage_paths: List[str]


def _safe_rollback(db: Session) -> None:
    try:
        db.rollback()
    except Exception:
        pass


def _parse_uuid(value: Any, *, field_name: str, error_code: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError) as exc:
        raise ValidationDomainError(
            code=error_code,
            message=f"Invalid UUID format for '{field_name}'.",
        ) from exc


def validate_relative_storage_path(
    storage_path: str,
    *,
    test_run_id: Optional[uuid.UUID] = None,
    evidence_store: Optional[EvidenceStore] = None,
) -> str:
    """Validate that storage_path is a clean relative run-scoped identifier without traversal."""
    if not isinstance(storage_path, str) or not storage_path.strip():
        raise ValidationDomainError(
            code="INVALID_EVIDENCE_PATH",
            message="Evidence storage_path must be a non-empty relative identifier.",
        )

    raw = storage_path.strip()
    if (
        "\x00" in raw
        or "\\" in raw
        or ":" in raw
        or raw.startswith("/")
    ):
        raise ValidationDomainError(
            code="INVALID_EVIDENCE_PATH",
            message="Absolute paths, backslashes, drive prefixes, and NUL bytes are forbidden in storage_path.",
        )

    parts = [p for p in raw.split("/") if p]
    if not parts or any(p in {".", ".."} for p in parts) or len(parts) != len(raw.split("/")):
        raise ValidationDomainError(
            code="INVALID_EVIDENCE_PATH",
            message="Path traversal or malformed path segments are forbidden in storage_path.",
        )

    normalized = "/".join(parts)
    if test_run_id is not None:
        expected_prefix = f"run-{test_run_id}/"
        if not normalized.startswith(expected_prefix) or len(parts) < 2:
            raise ValidationDomainError(
                code="INVALID_EVIDENCE_PATH",
                message="Evidence storage_path must remain scoped under the owning test run prefix.",
            )

    if isinstance(evidence_store, LocalEvidenceStore):
        try:
            evidence_store.resolve_safe_path(normalized)
        except EvidencePathError as exc:
            raise ValidationDomainError(
                code="INVALID_EVIDENCE_PATH",
                message="Evidence storage_path failed storage root containment checks.",
            ) from exc

    return normalized


def _sanitize_value(
    value: Any,
    *,
    secret_texts: Sequence[str],
    forbidden_roots: Sequence[str],
) -> Any:
    if isinstance(value, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            lower_key = key_str.strip().lower()
            if lower_key in _PATH_EXPOSURE_KEYS:
                continue
            if any(tok in lower_key for tok in _SENSITIVE_KEY_TOKENS):
                cleaned[key_str] = "[REDACTED]"
            else:
                cleaned[key_str] = _sanitize_value(
                    v, secret_texts=secret_texts, forbidden_roots=forbidden_roots
                )
        return cleaned

    if isinstance(value, list):
        return [
            _sanitize_value(item, secret_texts=secret_texts, forbidden_roots=forbidden_roots)
            for item in value
        ]

    if isinstance(value, str):
        sanitized = _BEARER_OR_JWT_RE.sub("[REDACTED]", value)
        sanitized = _URL_USERINFO_RE.sub(r"\1[REDACTED]:[REDACTED]@", sanitized)
        for secret in secret_texts:
            if secret and secret in sanitized:
                sanitized = sanitized.replace(secret, "[REDACTED]")
        for root_str in forbidden_roots:
            if root_str and root_str in sanitized:
                sanitized = sanitized.replace(root_str, "[REDACTED_PATH]")
        return sanitized

    return value


def sanitize_evidence_metadata(
    raw_metadata: Optional[Dict[str, Any]],
    *,
    evidence_store: Optional[EvidenceStore] = None,
    extra_secrets: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Strip host filesystem paths and redact credentials/tokens/cookies before persistence or return."""
    if not raw_metadata:
        return {}
    secret_list = [str(s) for s in (extra_secrets or []) if s]
    forbidden_roots: List[str] = []
    if isinstance(evidence_store, LocalEvidenceStore):
        forbidden_roots.append(str(evidence_store.root_dir))
        forbidden_roots.append(str(evidence_store.root_dir).replace("\\", "/"))
    cleaned = _sanitize_value(
        dict(raw_metadata),
        secret_texts=secret_list,
        forbidden_roots=forbidden_roots,
    )
    return cleaned if isinstance(cleaned, dict) else {}


def _to_safe_evidence_out(
    record: Evidence,
    *,
    evidence_store: Optional[EvidenceStore] = None,
) -> EvidenceOut:
    """Serialize ORM Evidence into safe EvidenceOut without host paths or sensitive metadata."""
    safe_path = validate_relative_storage_path(
        record.storage_path,
        test_run_id=record.test_run_id,
        evidence_store=evidence_store,
    )
    safe_meta = sanitize_evidence_metadata(record.evidence_metadata, evidence_store=evidence_store)
    return EvidenceOut(
        evidence_id=record.evidence_id,
        test_run_id=record.test_run_id,
        result_id=record.result_id,
        defect_id=record.defect_id,
        evidence_type=record.evidence_type,
        storage_path=safe_path,
        content_type=record.content_type,
        step_id=record.step_id,
        file_size_bytes=record.file_size_bytes,
        captured_at=record.captured_at,
        evidence_metadata=safe_meta or None,
        created_at=record.created_at,
    )


class EvidenceService:
    """Application service coordinating verified EvidenceStore artifacts with PostgreSQL metadata."""

    @staticmethod
    def _resolve_authorized_run_for_write(
        db: Session,
        test_run_id: uuid.UUID,
        current_user: Optional[User],
    ) -> TestRun:
        if current_user is not None:
            ensure_writer(current_user)
            return TestRunService.get_run_or_403(db, test_run_id, current_user)
        run = TestRunRepository.get_by_id(db, test_run_id)
        if not run:
            raise NotFoundError(code="TEST_RUN_NOT_FOUND", message="The requested test run does not exist.")
        return run

    @staticmethod
    def _validate_and_prepare_candidate(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        evidence_ref: EvidenceRef,
        evidence_store: EvidenceStore,
        result_id: Optional[uuid.UUID] = None,
        defect_id: Optional[uuid.UUID] = None,
        workflow_id: Optional[str] = None,
        task_id: Optional[str] = None,
        extra_secrets: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        ev_uuid = _parse_uuid(
            evidence_ref.evidence_id,
            field_name="evidence_id",
            error_code="INVALID_EVIDENCE_ID",
        )
        safe_path = validate_relative_storage_path(
            evidence_ref.storage_path,
            test_run_id=test_run_id,
            evidence_store=evidence_store,
        )

        if result_id is not None:
            res = db.get(TestResult, result_id)
            if not res or res.test_run_id != test_run_id:
                raise ValidationDomainError(
                    code="INVALID_TEST_RESULT_ASSOCIATION",
                    message="result_id does not exist or does not belong to the target test_run_id.",
                )

        if defect_id is not None:
            defect = db.get(Defect, defect_id)
            if not defect or defect.test_run_id != test_run_id:
                raise ValidationDomainError(
                    code="INVALID_DEFECT_ASSOCIATION",
                    message="defect_id does not exist or does not belong to the target test_run_id.",
                )

        try:
            verified_size = evidence_store.verify_artifact(safe_path)
        except EvidencePathError as exc:
            raise ValidationDomainError(
                code="INVALID_EVIDENCE_PATH",
                message="Evidence storage_path failed storage boundary checks.",
            ) from exc
        except EvidenceStorageError as exc:
            raise ValidationDomainError(
                code="EVIDENCE_ARTIFACT_MISSING",
                message="Evidence artifact does not exist or is unreadable in storage.",
            ) from exc

        if evidence_ref.file_size_bytes is not None and verified_size != evidence_ref.file_size_bytes:
            raise ValidationDomainError(
                code="EVIDENCE_SIZE_MISMATCH",
                message="Verified artifact size does not match reported EvidenceRef file_size_bytes.",
            )

        merged_meta: Dict[str, Any] = dict(evidence_ref.metadata or {})
        if evidence_ref.step_name:
            merged_meta.setdefault("step_name", evidence_ref.step_name)
        if task_id:
            merged_meta.setdefault("task_id", str(task_id))
        if workflow_id:
            merged_meta.setdefault("workflow_id", str(workflow_id))
        sanitized_meta = sanitize_evidence_metadata(
            merged_meta,
            evidence_store=evidence_store,
            extra_secrets=extra_secrets,
        )

        captured_at = evidence_ref.captured_at
        if captured_at.tzinfo is None:
            captured_at = captured_at.replace(tzinfo=timezone.utc)

        return {
            "evidence_id": ev_uuid,
            "test_run_id": test_run_id,
            "result_id": result_id,
            "defect_id": defect_id,
            "evidence_type": evidence_ref.evidence_type.value,
            "storage_path": safe_path,
            "content_type": evidence_ref.content_type,
            "step_id": evidence_ref.step_id,
            "file_size_bytes": verified_size,
            "captured_at": captured_at,
            "evidence_metadata": sanitized_meta or None,
        }

    @staticmethod
    def _persist_prepared_batch(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        prepared_items: List[Dict[str, Any]],
        evidence_store: EvidenceStore,
        on_duplicate: Literal["ignore", "raise"] = "ignore",
        cleanup_orphans_on_rollback: bool = False,
        actor_id: Optional[uuid.UUID] = None,
    ) -> List[Evidence]:
        if not prepared_items:
            return []

        results: List[Evidence] = []
        created_paths: List[str] = []

        try:
            for item in prepared_items:
                existing_by_id = EvidenceRepository.get_by_id(db, item["evidence_id"])
                if existing_by_id is not None:
                    if (
                        existing_by_id.test_run_id != test_run_id
                        or existing_by_id.storage_path != item["storage_path"]
                    ):
                        raise ConflictError(
                            code="EVIDENCE_ID_CONFLICT",
                            message="Evidence ID is already associated with a different test run or artifact.",
                        )
                    if on_duplicate == "raise":
                        raise ConflictError(
                            code="DUPLICATE_EVIDENCE",
                            message="Evidence metadata record already exists for this evidence_id.",
                        )
                    results.append(existing_by_id)
                    continue

                existing_by_path = EvidenceRepository.get_by_run_and_storage_path(
                    db, test_run_id, item["storage_path"]
                )
                if existing_by_path is not None:
                    if on_duplicate == "raise":
                        raise ConflictError(
                            code="DUPLICATE_EVIDENCE",
                            message="Evidence metadata record already exists for this run storage_path.",
                        )
                    results.append(existing_by_path)
                    continue

                created = EvidenceRepository.create(db, **item)
                results.append(created)
                created_paths.append(item["storage_path"])

            db.commit()
            for rec in results:
                db.refresh(rec)

            if created_paths:
                log_audit_event(
                    "EVIDENCE_PERSIST",
                    actor_id=str(actor_id) if actor_id else "system",
                    resource_type="test_run",
                    resource_id=str(test_run_id),
                    metadata={"persisted_count": len(created_paths)},
                )
            return results

        except AppError:
            _safe_rollback(db)
            raise
        except IntegrityError as exc:
            _safe_rollback(db)
            logger.warning(
                "evidence_persistence_integrity_conflict",
                test_run_id=str(test_run_id),
                error_type=type(exc).__name__,
            )
            raise ConflictError(
                code="EVIDENCE_DB_CONFLICT",
                message="Evidence persistence violated a database uniqueness or referential constraint.",
            ) from exc
        except (OperationalError, InterfaceError) as exc:
            _safe_rollback(db)
            if cleanup_orphans_on_rollback:
                for path in created_paths:
                    try:
                        evidence_store.delete_artifact(path)
                    except Exception:
                        pass
            logger.error(
                "evidence_persistence_db_unavailable",
                test_run_id=str(test_run_id),
                error_type=type(exc).__name__,
            )
            raise ServiceUnavailableError(
                code="DATABASE_UNAVAILABLE",
                message="Database is unavailable; evidence metadata could not be persisted.",
            ) from exc
        except SQLAlchemyError as exc:
            _safe_rollback(db)
            if cleanup_orphans_on_rollback:
                for path in created_paths:
                    try:
                        evidence_store.delete_artifact(path)
                    except Exception:
                        pass
            logger.error(
                "evidence_persistence_failed",
                test_run_id=str(test_run_id),
                error_type=type(exc).__name__,
            )
            raise AppError(
                code="EVIDENCE_PERSISTENCE_FAILED",
                message="Database transaction failed during evidence metadata persistence.",
                status_code=500,
            ) from exc

    @staticmethod
    def persist_evidence_ref(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        evidence_ref: EvidenceRef,
        evidence_store: EvidenceStore,
        result_id: Optional[uuid.UUID] = None,
        defect_id: Optional[uuid.UUID] = None,
        workflow_id: Optional[str] = None,
        task_id: Optional[str] = None,
        current_user: Optional[User] = None,
        on_duplicate: Literal["ignore", "raise"] = "ignore",
        cleanup_orphans_on_rollback: bool = False,
        extra_secrets: Optional[Iterable[str]] = None,
    ) -> EvidenceOut:
        """Verify an EvidenceStore artifact and atomically persist its PostgreSQL metadata row."""
        run = EvidenceService._resolve_authorized_run_for_write(db, test_run_id, current_user)
        if run.status == "cancelled":
            raise ConflictError(
                code="TEST_RUN_CANCELLED",
                message="Cannot persist evidence for a cancelled test run.",
            )

        prepared = EvidenceService._validate_and_prepare_candidate(
            db,
            test_run_id=test_run_id,
            evidence_ref=evidence_ref,
            evidence_store=evidence_store,
            result_id=result_id,
            defect_id=defect_id,
            workflow_id=workflow_id,
            task_id=task_id,
            extra_secrets=extra_secrets,
        )
        persisted = EvidenceService._persist_prepared_batch(
            db,
            test_run_id=test_run_id,
            prepared_items=[prepared],
            evidence_store=evidence_store,
            on_duplicate=on_duplicate,
            cleanup_orphans_on_rollback=cleanup_orphans_on_rollback,
            actor_id=current_user.user_id if current_user else None,
        )
        return _to_safe_evidence_out(persisted[0], evidence_store=evidence_store)

    @staticmethod
    def persist_engine_result(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        engine_result: EngineExecutionResult,
        evidence_store: EvidenceStore,
        execution_request: Optional[ExecutionRequest] = None,
        result_id_by_step_id: Optional[Dict[str, uuid.UUID]] = None,
        result_id_by_task_id: Optional[Dict[str, uuid.UUID]] = None,
        default_result_id: Optional[uuid.UUID] = None,
        current_user: Optional[User] = None,
        on_duplicate: Literal["ignore", "raise"] = "ignore",
        allow_cancelled: bool = False,
        cleanup_orphans_on_rollback: bool = False,
        extra_secrets: Optional[Iterable[str]] = None,
    ) -> List[EvidenceOut]:
        """Persist all verified evidence metadata produced by an EngineExecutionResult."""
        run = EvidenceService._resolve_authorized_run_for_write(db, test_run_id, current_user)
        if run.status == "cancelled":
            raise ConflictError(
                code="TEST_RUN_CANCELLED",
                message="Cannot persist evidence for a cancelled test run.",
            )

        workflow_by_task: Dict[str, str] = {}
        if execution_request is not None:
            for task in execution_request.tasks:
                workflow_by_task[str(task.task_id)] = str(task.workflow_id)

        step_map = result_id_by_step_id or {}
        task_map = result_id_by_task_id or {}

        # Deduplicate across step_outcomes[*].evidence and engine_result.evidence,
        # preferring step_outcomes entries so step/task -> result_id associations are preserved.
        candidates_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for outcome in engine_result.step_outcomes:
            resolved_result_id = (
                (step_map.get(outcome.step_id) if outcome.step_id else None)
                or task_map.get(outcome.task_id)
                or default_result_id
            )
            wf_id = workflow_by_task.get(outcome.task_id)
            for ev in outcome.evidence:
                key = (str(ev.evidence_id), ev.storage_path.strip())
                if key not in candidates_by_key:
                    candidates_by_key[key] = {
                        "ref": ev,
                        "result_id": resolved_result_id,
                        "task_id": outcome.task_id,
                        "workflow_id": wf_id,
                    }

        for ev in engine_result.evidence:
            key = (str(ev.evidence_id), ev.storage_path.strip())
            if key not in candidates_by_key:
                meta_task_id = str((ev.metadata or {}).get("task_id") or "")
                resolved_result_id = (
                    (step_map.get(ev.step_id) if ev.step_id else None)
                    or (task_map.get(meta_task_id) if meta_task_id else None)
                    or default_result_id
                )
                wf_id = workflow_by_task.get(meta_task_id) if meta_task_id else None
                candidates_by_key[key] = {
                    "ref": ev,
                    "result_id": resolved_result_id,
                    "task_id": meta_task_id or None,
                    "workflow_id": wf_id,
                }

        if engine_result.status == ExecutionStatus.CANCELLED and not allow_cancelled:
            if candidates_by_key:
                raise ConflictError(
                    code="TEST_RUN_CANCELLED",
                    message="Refusing to persist evidence captured in a cancelled execution result.",
                )
            return []

        # Validate every artifact BEFORE staging any DB inserts to prevent partial commits.
        prepared_batch = [
            EvidenceService._validate_and_prepare_candidate(
                db,
                test_run_id=test_run_id,
                evidence_ref=entry["ref"],
                evidence_store=evidence_store,
                result_id=entry["result_id"],
                workflow_id=entry["workflow_id"],
                task_id=entry["task_id"],
                extra_secrets=extra_secrets,
            )
            for entry in candidates_by_key.values()
        ]

        persisted = EvidenceService._persist_prepared_batch(
            db,
            test_run_id=test_run_id,
            prepared_items=prepared_batch,
            evidence_store=evidence_store,
            on_duplicate=on_duplicate,
            cleanup_orphans_on_rollback=cleanup_orphans_on_rollback,
            actor_id=current_user.user_id if current_user else None,
        )
        return [_to_safe_evidence_out(rec, evidence_store=evidence_store) for rec in persisted]

    @staticmethod
    def persist_execution_result(
        db: Session,
        *,
        execution_result: ExecutionResult,
        evidence_store: EvidenceStore,
        execution_request: Optional[ExecutionRequest] = None,
        result_id_by_step_id: Optional[Dict[str, uuid.UUID]] = None,
        result_id_by_task_id: Optional[Dict[str, uuid.UUID]] = None,
        default_result_id: Optional[uuid.UUID] = None,
        current_user: Optional[User] = None,
        on_duplicate: Literal["ignore", "raise"] = "ignore",
        allow_cancelled: bool = False,
        cleanup_orphans_on_rollback: bool = False,
        extra_secrets: Optional[Iterable[str]] = None,
    ) -> List[EvidenceOut]:
        """Persist verified evidence across all engine results within an ExecutionResult."""
        saved: List[EvidenceOut] = []
        for engine_res in execution_result.engine_results.values():
            saved.extend(
                EvidenceService.persist_engine_result(
                    db,
                    test_run_id=execution_result.test_run_id,
                    engine_result=engine_res,
                    evidence_store=evidence_store,
                    execution_request=execution_request,
                    result_id_by_step_id=result_id_by_step_id,
                    result_id_by_task_id=result_id_by_task_id,
                    default_result_id=default_result_id,
                    current_user=current_user,
                    on_duplicate=on_duplicate,
                    allow_cancelled=allow_cancelled,
                    cleanup_orphans_on_rollback=cleanup_orphans_on_rollback,
                    extra_secrets=extra_secrets,
                )
            )
        return saved

    @staticmethod
    def get_evidence_or_403(
        db: Session,
        *,
        evidence_id: uuid.UUID,
        current_user: User,
        evidence_store: Optional[EvidenceStore] = None,
    ) -> EvidenceOut:
        """Retrieve a single Evidence metadata record after verifying project ownership/RBAC."""
        rec = EvidenceRepository.get_by_id(db, evidence_id)
        if not rec:
            raise NotFoundError(code="EVIDENCE_NOT_FOUND", message="The requested evidence record does not exist.")
        TestRunService.get_run_or_403(db, rec.test_run_id, current_user)
        return _to_safe_evidence_out(rec, evidence_store=evidence_store)

    @staticmethod
    def list_by_run(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        current_user: User,
        evidence_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "created_at",
        sort_order: str = "asc",
        evidence_store: Optional[EvidenceStore] = None,
    ) -> Tuple[List[EvidenceOut], Dict[str, int]]:
        """List sanitized Evidence metadata records for an owned test run."""
        TestRunService.get_run_or_403(db, test_run_id, current_user)
        items, meta = EvidenceRepository.list_by_run(
            db,
            test_run_id=test_run_id,
            evidence_type=evidence_type,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )
        return [_to_safe_evidence_out(rec, evidence_store=evidence_store) for rec in items], meta

    @staticmethod
    def list_by_result(
        db: Session,
        *,
        result_id: uuid.UUID,
        current_user: User,
        evidence_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "created_at",
        sort_order: str = "asc",
        evidence_store: Optional[EvidenceStore] = None,
    ) -> Tuple[List[EvidenceOut], Dict[str, int]]:
        """List sanitized Evidence metadata records linked to an owned TestResult."""
        res = db.get(TestResult, result_id)
        if not res:
            raise NotFoundError(code="TEST_RESULT_NOT_FOUND", message="The requested test result does not exist.")
        TestRunService.get_run_or_403(db, res.test_run_id, current_user)
        items, meta = EvidenceRepository.list_by_result(
            db,
            result_id=result_id,
            evidence_type=evidence_type,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_order=sort_order,
        )
        return [_to_safe_evidence_out(rec, evidence_store=evidence_store) for rec in items], meta

    @staticmethod
    def retrieve_artifact_bytes(
        db: Session,
        *,
        evidence_id: uuid.UUID,
        current_user: User,
        evidence_store: EvidenceStore,
    ) -> Tuple[EvidenceOut, bytes]:
        """Verify ownership and relative path before loading artifact bytes from EvidenceStore."""
        rec = EvidenceRepository.get_by_id(db, evidence_id)
        if not rec:
            raise NotFoundError(code="EVIDENCE_NOT_FOUND", message="The requested evidence record does not exist.")
        TestRunService.get_run_or_403(db, rec.test_run_id, current_user)

        safe_path = validate_relative_storage_path(
            rec.storage_path,
            test_run_id=rec.test_run_id,
            evidence_store=evidence_store,
        )
        try:
            payload = evidence_store.read_artifact(safe_path)
        except EvidencePathError as exc:
            raise ValidationDomainError(
                code="INVALID_EVIDENCE_PATH",
                message="Evidence storage_path failed storage boundary checks.",
            ) from exc
        except EvidenceStorageError as exc:
            raise NotFoundError(
                code="EVIDENCE_ARTIFACT_MISSING",
                message="Evidence artifact file is missing or unreadable in storage.",
            ) from exc
        except OSError as exc:
            raise ServiceUnavailableError(
                code="EVIDENCE_STORAGE_ERROR",
                message="Evidence artifact could not be read from storage.",
            ) from exc

        return _to_safe_evidence_out(rec, evidence_store=evidence_store), payload

    @staticmethod
    def find_orphaned_artifacts(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        evidence_store: EvidenceStore,
        current_user: Optional[User] = None,
    ) -> EvidenceReconciliationReport:
        """Identify run files in EvidenceStore lacking a PostgreSQL Evidence row (or broken DB links)."""
        if current_user is not None:
            TestRunService.get_run_or_403(db, test_run_id, current_user)
        else:
            run = TestRunRepository.get_by_id(db, test_run_id)
            if not run:
                raise NotFoundError(code="TEST_RUN_NOT_FOUND", message="The requested test run does not exist.")

        db_records = EvidenceRepository.list_all_by_run(db, test_run_id)
        db_paths = {rec.storage_path for rec in db_records}
        stored_paths = evidence_store.list_run_artifacts(test_run_id)

        orphans = [path for path in stored_paths if path not in db_paths]
        broken_ids: List[uuid.UUID] = []
        for rec in db_records:
            try:
                safe_path = validate_relative_storage_path(
                    rec.storage_path,
                    test_run_id=test_run_id,
                    evidence_store=evidence_store,
                )
                evidence_store.verify_artifact(safe_path)
            except (ValidationDomainError, EvidenceStorageError):
                broken_ids.append(rec.evidence_id)

        return EvidenceReconciliationReport(
            test_run_id=test_run_id,
            orphaned_storage_paths=orphans,
            broken_db_evidence_ids=broken_ids,
            deleted_storage_paths=[],
        )

    @staticmethod
    def cleanup_orphaned_artifacts(
        db: Session,
        *,
        test_run_id: uuid.UUID,
        evidence_store: EvidenceStore,
        current_user: Optional[User] = None,
        dry_run: bool = False,
    ) -> EvidenceReconciliationReport:
        """Delete orphaned run artifacts in EvidenceStore that have no PostgreSQL metadata record."""
        if current_user is not None:
            ensure_writer(current_user)

        report = EvidenceService.find_orphaned_artifacts(
            db,
            test_run_id=test_run_id,
            evidence_store=evidence_store,
            current_user=current_user,
        )
        deleted: List[str] = []
        if not dry_run:
            for rel_path in report.orphaned_storage_paths:
                safe_path = validate_relative_storage_path(
                    rel_path,
                    test_run_id=test_run_id,
                    evidence_store=evidence_store,
                )
                if evidence_store.delete_artifact(safe_path):
                    deleted.append(safe_path)
            if deleted:
                log_audit_event(
                    "EVIDENCE_ORPHAN_CLEANUP",
                    actor_id=str(current_user.user_id) if current_user else "system",
                    resource_type="test_run",
                    resource_id=str(test_run_id),
                    metadata={"deleted_count": len(deleted)},
                )

        return EvidenceReconciliationReport(
            test_run_id=report.test_run_id,
            orphaned_storage_paths=report.orphaned_storage_paths,
            broken_db_evidence_ids=report.broken_db_evidence_ids,
            deleted_storage_paths=deleted,
        )
