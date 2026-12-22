"""Deterministic TargetAuthorization management & runtime safety enforcement (Phase 5.2)."""

from datetime import datetime, timezone
import math
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse
import uuid
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.cache import CacheBackend, get_cache_backend
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    RateLimitError,
    ServiceUnavailableError,
    ValidationDomainError,
)
from app.core.middleware import log_audit_event
from app.core.security import validate_target_url
from app.models import Application, Project, TargetAuthorization, User
from app.schemas.security_authorization import TargetAuthorizationCreate
from app.services.evidence_service import sanitize_text_secrets
from app.services.platform_service import ensure_writer, get_owned_project_or_403

MAX_SECURITY_REQUEST_TIMEOUT_SECONDS = 30.0
MAX_SECURITY_REQUEST_BYTES = 1 * 1024 * 1024  # 1 MiB


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _path_matches_prefix(path: str, prefix: str) -> bool:
    norm_path = path or "/"
    if prefix == "/":
        return norm_path.startswith("/")
    clean_prefix = prefix.rstrip("/")
    return norm_path == clean_prefix or norm_path.startswith(clean_prefix + "/")


class TargetAuthorizationService:
    """
    Manages explicit TargetAuthorization records and enforces per-request runtime safety:
    - Active / unexpired / unrevoked checks
    - Exact domain, port, scheme, and path-prefix allowlists
    - Existing SSRF & DNS rebinding protections (app.core.security.validate_target_url)
    - Out-of-scope redirect rejection
    - Per-authorization rate limiting & bounded concurrency (fail-closed on Redis outage)
    - Secret-redacted structured audit trail
    """

    @staticmethod
    def create_authorization(
        db: Session,
        *,
        project_id: uuid.UUID,
        payload: TargetAuthorizationCreate,
        current_user: User,
    ) -> TargetAuthorization:
        ensure_writer(current_user)
        project = get_owned_project_or_403(db, project_id, current_user)
        app_row = db.get(Application, payload.application_id)
        if app_row is None:
            raise NotFoundError(code="APPLICATION_NOT_FOUND", message="Target application does not exist.")
        if project.application_id is not None and project.application_id != app_row.application_id:
            raise ValidationDomainError(
                code="TARGET_APPLICATION_MISMATCH",
                message="Authorized application must match the project's registered target application.",
            )
        if payload.environment == "production" and current_user.role != "admin":
            raise AuthorizationError(
                code="PRODUCTION_AUTH_REQUIRES_ADMIN",
                message="Authorizing production targets requires an admin role.",
            )

        now = datetime.now(timezone.utc)
        valid_from = _ensure_utc(payload.valid_from) if payload.valid_from else now
        valid_until = _ensure_utc(payload.valid_until)
        if valid_until <= valid_from or valid_until <= now:
            raise ValidationDomainError(
                code="INVALID_AUTHORIZATION_WINDOW",
                message="valid_until must be in the future and later than valid_from.",
            )

        safe_note = sanitize_text_secrets(payload.authorization_note) if payload.authorization_note else None
        auth = TargetAuthorization(
            project_id=project.project_id,
            application_id=app_row.application_id,
            approved_by=current_user.user_id,
            environment=payload.environment,
            allowed_domains=list(payload.allowed_domains),
            allowed_ports=list(payload.allowed_ports),
            allowed_path_prefixes=list(payload.allowed_path_prefixes),
            max_rps=payload.max_rps,
            max_concurrency=payload.max_concurrency,
            allow_destructive=payload.allow_destructive,
            status="active",
            authorization_note=safe_note,
            valid_from=valid_from,
            valid_until=valid_until,
        )
        db.add(auth)
        db.commit()
        db.refresh(auth)

        log_audit_event(
            "SECURITY_AUTHORIZATION_CREATED",
            actor_id=str(current_user.user_id),
            resource_type="target_authorization",
            resource_id=str(auth.authorization_id),
            metadata={
                "project_id": str(project.project_id),
                "application_id": str(app_row.application_id),
                "environment": auth.environment,
                "max_rps": auth.max_rps,
                "max_concurrency": auth.max_concurrency,
                "allow_destructive": auth.allow_destructive,
            },
        )
        return auth

    @staticmethod
    def get_authorization_or_403(
        db: Session,
        authorization_id: uuid.UUID,
        current_user: User,
    ) -> TargetAuthorization:
        auth = db.get(TargetAuthorization, authorization_id)
        if auth is None:
            raise NotFoundError(
                code="AUTHORIZATION_NOT_FOUND",
                message="The requested target authorization does not exist.",
            )
        try:
            get_owned_project_or_403(db, auth.project_id, current_user)
        except AuthorizationError:
            # Do not reveal existence of another user's authorization
            raise NotFoundError(
                code="AUTHORIZATION_NOT_FOUND",
                message="The requested target authorization does not exist.",
            )
        return auth

    @staticmethod
    def list_project_authorizations(
        db: Session,
        *,
        project_id: uuid.UUID,
        current_user: User,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[TargetAuthorization], Dict[str, int]]:
        get_owned_project_or_403(db, project_id, current_user)
        stmt = (
            select(TargetAuthorization)
            .where(TargetAuthorization.project_id == project_id)
            .order_by(TargetAuthorization.created_at.desc())
        )
        all_items = list(db.execute(stmt).scalars().all())
        total = len(all_items)
        total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
        start = (page - 1) * page_size
        return all_items[start : start + page_size], {
            "page": page,
            "page_size": page_size,
            "total_items": total,
            "total_pages": total_pages,
        }

    @staticmethod
    def revoke_authorization(
        db: Session,
        *,
        authorization_id: uuid.UUID,
        current_user: User,
        reason: Optional[str] = None,
    ) -> TargetAuthorization:
        ensure_writer(current_user)
        auth = TargetAuthorizationService.get_authorization_or_403(db, authorization_id, current_user)
        if auth.status == "revoked":
            return auth
        if auth.status == "expired":
            raise ConflictError(
                code="AUTHORIZATION_ALREADY_EXPIRED",
                message="Cannot revoke an authorization that has already expired.",
            )

        now = datetime.now(timezone.utc)
        auth.status = "revoked"
        auth.revoked_at = now
        auth.revoked_by = current_user.user_id
        auth.revocation_reason = sanitize_text_secrets(reason) if reason else None
        db.commit()
        db.refresh(auth)

        log_audit_event(
            "SECURITY_AUTHORIZATION_REVOKED",
            actor_id=str(current_user.user_id),
            resource_type="target_authorization",
            resource_id=str(auth.authorization_id),
            metadata={"project_id": str(auth.project_id)},
        )
        return auth

    @staticmethod
    def validate_active_authorization(
        db: Session,
        *,
        authorization_id: uuid.UUID,
        project_id: uuid.UUID,
        now: Optional[datetime] = None,
        actor_id: str = "security_engine",
    ) -> TargetAuthorization:
        """Verify authorization exists, belongs to project, is active, unrevoked, and unexpired."""
        auth = db.get(TargetAuthorization, authorization_id)
        if auth is None:
            log_audit_event(
                "SECURITY_AUTH_REJECTED",
                actor_id=actor_id,
                resource_type="target_authorization",
                resource_id=str(authorization_id),
                outcome="denied",
                metadata={"reason": "not_found"},
            )
            raise AuthorizationError(
                code="AUTHORIZATION_REQUIRED",
                message="Valid target authorization is required before security execution.",
            )
        if auth.project_id != project_id:
            log_audit_event(
                "SECURITY_AUTH_REJECTED",
                actor_id=actor_id,
                resource_type="target_authorization",
                resource_id=str(authorization_id),
                outcome="denied",
                metadata={"reason": "wrong_project"},
            )
            raise AuthorizationError(
                code="AUTHORIZATION_PROJECT_MISMATCH",
                message="Target authorization does not belong to the requested project.",
            )
        if auth.status == "revoked":
            log_audit_event(
                "SECURITY_AUTH_REJECTED",
                actor_id=actor_id,
                resource_type="target_authorization",
                resource_id=str(authorization_id),
                outcome="denied",
                metadata={"reason": "revoked"},
            )
            raise AuthorizationError(
                code="AUTHORIZATION_REVOKED",
                message="Target authorization has been revoked.",
            )

        current_time = _ensure_utc(now or datetime.now(timezone.utc))
        valid_from = _ensure_utc(auth.valid_from)
        valid_until = _ensure_utc(auth.valid_until)
        if current_time < valid_from:
            raise AuthorizationError(
                code="AUTHORIZATION_NOT_YET_VALID",
                message="Target authorization validity window has not started yet.",
            )
        if current_time >= valid_until or auth.status == "expired":
            if auth.status != "expired":
                auth.status = "expired"
                db.commit()
            log_audit_event(
                "SECURITY_AUTHORIZATION_EXPIRED",
                actor_id=actor_id,
                resource_type="target_authorization",
                resource_id=str(authorization_id),
                outcome="denied",
                metadata={"project_id": str(project_id)},
            )
            raise AuthorizationError(
                code="AUTHORIZATION_EXPIRED",
                message="Target authorization has expired.",
            )
        return auth

    @classmethod
    def validate_outbound_request(
        cls,
        db: Session,
        *,
        authorization_id: uuid.UUID,
        project_id: uuid.UUID,
        url: str,
        is_redirect: bool = False,
        resolve_dns: bool = True,
        enforce_rate_limit: bool = False,
        require_distributed_controls: bool = False,
        cache: Optional[CacheBackend] = None,
        now: Optional[datetime] = None,
        actor_id: str = "security_engine",
    ) -> TargetAuthorization:
        """
        Validate EVERY outbound security request (and redirect hop) against active
        TargetAuthorization scope, SSRF/DNS rebinding rules, and rate limits.
        """
        auth = cls.validate_active_authorization(
            db,
            authorization_id=authorization_id,
            project_id=project_id,
            now=now,
            actor_id=actor_id,
        )

        # 1. Reuse existing SSRF / scheme / IP / DNS rebinding protections
        safe_url = validate_target_url(url, resolve_dns=resolve_dns)
        parsed = urlparse(safe_url)
        host = (parsed.hostname or "").lower()
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"

        # 2. Exact domain check (case-insensitive, no wildcards)
        allowed_hosts = {d.lower() for d in (auth.allowed_domains or [])}
        if host not in allowed_hosts:
            cls._audit_scope_reject(auth, actor_id, "domain_out_of_scope", is_redirect)
            raise AuthorizationError(
                code="REDIRECT_OUT_OF_SCOPE" if is_redirect else "DOMAIN_OUT_OF_SCOPE",
                message=f"Target host '{host}' is not within the approved authorization scope.",
            )

        # 3. Port allowlist
        if port not in set(int(p) for p in (auth.allowed_ports or [])):
            cls._audit_scope_reject(auth, actor_id, "port_out_of_scope", is_redirect)
            raise AuthorizationError(
                code="PORT_OUT_OF_SCOPE",
                message=f"Target port {port} is not permitted by this authorization.",
            )

        # 4. Path prefix allowlist
        if not any(_path_matches_prefix(path, p) for p in (auth.allowed_path_prefixes or [])):
            cls._audit_scope_reject(auth, actor_id, "path_out_of_scope", is_redirect)
            raise AuthorizationError(
                code="PATH_OUT_OF_SCOPE",
                message="Target URL path is outside the approved authorization prefixes.",
            )

        # 5. Optional per-authorization RPS limit (fail closed when distributed required)
        if enforce_rate_limit:
            backend = cache or get_cache_backend()
            if require_distributed_controls and not backend.is_redis_connected():
                raise ServiceUnavailableError(
                    code="SECURITY_SAFETY_UNAVAILABLE",
                    message="Distributed Redis safety controls unavailable; security request blocked (fail-closed).",
                )
            count, ttl = backend.incr_with_window(f"sec_rps:{auth.authorization_id}", window_seconds=1)
            if count > auth.max_rps:
                raise RateLimitError(retry_after=max(1, ttl))

        return auth

    @staticmethod
    def acquire_concurrency_slot(
        auth: TargetAuthorization,
        *,
        worker_id: str,
        ttl_seconds: int = 300,
        require_distributed_controls: bool = False,
        cache: Optional[CacheBackend] = None,
    ) -> str:
        """Acquire one of auth.max_concurrency execution slots (ownership-aware)."""
        backend = cache or get_cache_backend()
        for idx in range(1, max(1, int(auth.max_concurrency)) + 1):
            slot_key = f"lock:sec_slot:{auth.authorization_id}:{idx}"
            try:
                token = backend.acquire_lock(
                    slot_key,
                    ttl_seconds=ttl_seconds,
                    require_distributed=require_distributed_controls,
                )
            except RuntimeError as exc:
                raise ServiceUnavailableError(
                    code="SECURITY_SAFETY_UNAVAILABLE",
                    message="Distributed concurrency control unavailable; execution blocked (fail-closed).",
                ) from exc
            if token is not None:
                return f"{slot_key}|{token}"
        raise ConflictError(
            code="SECURITY_CONCURRENCY_LIMIT_EXCEEDED",
            message=f"Maximum concurrent security workers ({auth.max_concurrency}) reached for this authorization.",
        )

    @staticmethod
    def release_concurrency_slot(slot_handle: str, *, cache: Optional[CacheBackend] = None) -> bool:
        """Release a previously acquired slot strictly by ownership token."""
        if not slot_handle or "|" not in slot_handle:
            return False
        slot_key, token = slot_handle.split("|", 1)
        backend = cache or get_cache_backend()
        return backend.release_lock(slot_key, token)

    @staticmethod
    def _audit_scope_reject(
        auth: TargetAuthorization,
        actor_id: str,
        reason: str,
        is_redirect: bool,
    ) -> None:
        log_audit_event(
            "SECURITY_SCOPE_REJECTED",
            actor_id=actor_id,
            resource_type="target_authorization",
            resource_id=str(auth.authorization_id),
            outcome="denied",
            metadata={
                "project_id": str(auth.project_id),
                "reason": reason,
                "is_redirect": is_redirect,
            },
        )
