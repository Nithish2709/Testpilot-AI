"""HTTP middleware for Request ID, Correlation ID, Payload Size Limits, and Audit Logging."""

import uuid
from typing import Any, Dict, Optional
from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from app.core.config import get_settings
from app.core.exceptions import build_error_response
from app.core.logging import correlation_id_ctx, get_logger, request_id_ctx

audit_logger = get_logger("audit")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Assigns request_id and correlation_id, enforces payload size limits, and emits access telemetry."""

    async def dispatch(self, request: Request, call_next) -> Response:
        settings = get_settings()
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        corr_id = request.headers.get("X-Correlation-ID") or req_id

        req_token = request_id_ctx.set(req_id)
        corr_token = correlation_id_ctx.set(corr_id)

        try:
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    if int(content_length) > settings.max_request_size_bytes:
                        return build_error_response(
                            status_code=413,
                            code="PAYLOAD_TOO_LARGE",
                            message=f"Request exceeds maximum allowed size of {settings.max_request_size_bytes} bytes.",
                        )
                except ValueError:
                    pass

            if request.method in {"POST", "PUT", "PATCH"}:
                body = await request.body()
                if len(body) > settings.max_request_size_bytes:
                    return build_error_response(
                        status_code=413,
                        code="PAYLOAD_TOO_LARGE",
                        message=f"Request exceeds maximum allowed size of {settings.max_request_size_bytes} bytes.",
                    )

            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            response.headers["X-Correlation-ID"] = corr_id
            return response
        finally:
            request_id_ctx.reset(req_token)
            correlation_id_ctx.reset(corr_token)


def log_audit_event(
    action: str,
    actor_id: Optional[str] = None,
    resource_type: Optional[str] = None,
    resource_id: Optional[str] = None,
    outcome: str = "success",
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    """Emit structured audit log entry without sensitive secrets."""
    audit_logger.info(
        "audit_event",
        action=action,
        actor_id=str(actor_id) if actor_id else None,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id else None,
        outcome=outcome,
        metadata=metadata or {},
    )
