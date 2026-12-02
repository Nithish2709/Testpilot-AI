"""Structured logging with request/correlation ID binding and secret redaction."""

import logging
import re
from contextvars import ContextVar
from typing import Any, Dict, MutableMapping
import structlog

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
correlation_id_ctx: ContextVar[str] = ContextVar("correlation_id", default="-")

SENSITIVE_KEYS = {
    "password",
    "password_hash",
    "secret",
    "jwt_secret_key",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "api_key",
    "api-subscription-key",
    "openrouter_api_key",
    "groq_api_key",
    "sarvam_api_key",
    "x-api-key",
}

TOKEN_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-_\.=]+", re.IGNORECASE)
KEY_PREFIX_PATTERN = re.compile(r"\b(sk-or-v1-|gsk_|sk_)[A-Za-z0-9\-_]{6,}\b")


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        redacted = TOKEN_PATTERN.sub(r"\1[REDACTED]", value)
        redacted = KEY_PREFIX_PATTERN.sub(r"\1[REDACTED]", redacted)
        return redacted
    if isinstance(value, dict):
        return _redact_dict(value)
    if isinstance(value, list):
        return [_redact_value(v) for v in value]
    return value


def _redact_dict(data: Dict[str, Any]) -> Dict[str, Any]:
    cleaned: Dict[str, Any] = {}
    for k, v in data.items():
        if str(k).lower() in SENSITIVE_KEYS:
            cleaned[k] = "[REDACTED]"
        else:
            cleaned[k] = _redact_value(v)
    return cleaned


def add_request_context(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    event_dict["request_id"] = request_id_ctx.get("-")
    event_dict["correlation_id"] = correlation_id_ctx.get("-")
    return event_dict


def redact_secrets(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    for key in list(event_dict.keys()):
        if str(key).lower() in SENSITIVE_KEYS:
            event_dict[key] = "[REDACTED]"
        else:
            event_dict[key] = _redact_value(event_dict[key])
    return event_dict


def configure_logging(level: int = logging.INFO) -> None:
    """Configure structlog and stdlib logging with JSON/structured processors."""
    logging.basicConfig(format="%(message)s", level=level)
    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            add_request_context,
            redact_secrets,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "testpilot") -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
