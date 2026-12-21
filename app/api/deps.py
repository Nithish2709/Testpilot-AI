"""FastAPI dependency injection: database sessions, JWT authentication, RBAC, rate limiting, and idempotency."""

from typing import Callable, Generator, Optional
import uuid
from fastapi import Depends, Header, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session
from app.core.cache import idempotency_store, rate_limiter
from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, AuthorizationError, RateLimitError
from app.core.security import decode_token
from app.db.session import get_session_factory
from app.execution.evidence_store import DEFAULT_EVIDENCE_ROOT_DIR, EvidenceStore, LocalEvidenceStore
from app.models import User
from app.repositories.domain import UserRepository

bearer_scheme = HTTPBearer(auto_error=False)


def get_db_session() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy database session per request."""
    factory = get_session_factory()
    db = factory()
    try:
        yield db
    finally:
        db.close()


def get_evidence_store() -> EvidenceStore:
    """Provide the configured EvidenceStore backend (overridable in tests)."""
    settings = get_settings()
    root = settings.evidence_root_dir or DEFAULT_EVIDENCE_ROOT_DIR
    return LocalEvidenceStore(root_dir=root)


def get_report_export_store():
    """Provide the private LocalReportExportStore backend (overridable in tests)."""
    from app.services.report_export_service import DEFAULT_EXPORT_ROOT_DIR, LocalReportExportStore

    return LocalReportExportStore(root_dir=DEFAULT_EXPORT_ROOT_DIR)


_orchestration_service_singleton = None


def get_execution_orchestration_service():
    """
    Lazily return the shared ExecutionOrchestrationService for API cancellation wiring.

    Overridable via app.dependency_overrides in tests. Does not eagerly import Locust or
    Playwright during FastAPI startup.
    """
    global _orchestration_service_singleton
    if _orchestration_service_singleton is None:
        from app.workers.tasks import _build_default_orchestration_service

        _orchestration_service_singleton = _build_default_orchestration_service()
    return _orchestration_service_singleton


def enforce_rate_limit(request: Request) -> None:
    """Apply shared Redis-backed rate limit per client IP/identity."""
    settings = get_settings()
    client_host = request.client.host if request.client else "unknown"
    key_id = f"{client_host}:{request.url.path}"
    allowed, _, retry_after = rate_limiter.check(
        key_id,
        limit=settings.rate_limit_requests,
        window_seconds=settings.rate_limit_window_seconds,
    )
    if not allowed:
        raise RateLimitError(retry_after=retry_after)


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db_session),
) -> User:
    """Validate Bearer JWT token and load current user from DB."""
    if not credentials or not credentials.credentials:
        raise AuthenticationError(code="MISSING_TOKEN", message="Authentication token is required.")

    payload = decode_token(credentials.credentials, expected_type="access")
    try:
        user_id = uuid.UUID(payload["sub"])
    except (KeyError, ValueError) as exc:
        raise AuthenticationError(code="INVALID_TOKEN", message="Malformed subject claim.") from exc

    user = UserRepository.get_by_id(db, user_id)
    if not user:
        raise AuthenticationError(code="USER_NOT_FOUND", message="User associated with token no longer exists.")
    return user


def require_roles(*allowed_roles: str) -> Callable[[User], User]:
    """FastAPI dependency factory enforcing RBAC roles."""

    def _checker(current_user: User = Depends(get_current_user)) -> User:
        normalized_role = "developer" if current_user.role == "user" else current_user.role
        if normalized_role not in allowed_roles and current_user.role not in allowed_roles:
            raise AuthorizationError(
                code="INSUFFICIENT_PERMISSIONS",
                message=f"Action requires one of roles: {', '.join(allowed_roles)}.",
            )
        return current_user

    return _checker


def get_idempotency_key(idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key")) -> Optional[str]:
    return idempotency_key.strip() if idempotency_key else None


def check_idempotent_replay(scope: str, key: Optional[str]) -> Optional[dict]:
    if not key:
        return None
    return idempotency_store.get_record(scope, key)


def store_idempotent_result(scope: str, key: Optional[str], status_code: int, body: dict) -> None:
    if key:
        idempotency_store.save_record(scope, key, status_code, body)
