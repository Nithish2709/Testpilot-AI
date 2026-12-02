"""Translated AI Gateway errors distinguishing retryable transient errors from permanent errors."""

from typing import Optional


class GatewayError(Exception):
    """Base error raised by provider adapters or the gateway router."""

    retryable: bool = False
    fallback_eligible: bool = False
    error_code: str = "GATEWAY_ERROR"

    def __init__(
        self,
        message: str,
        provider: Optional[str] = None,
        model_id: Optional[str] = None,
        status_code: Optional[int] = None,
        retry_after_seconds: Optional[float] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.provider = provider
        self.model_id = model_id
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


# --- Retryable & Fallback-Eligible Errors ---

class ProviderRateLimitError(GatewayError):
    retryable = True
    fallback_eligible = True
    error_code = "PROVIDER_RATE_LIMIT"


class ProviderQuotaExhaustedError(GatewayError):
    retryable = False  # No point immediately retrying same quota-exhausted provider
    fallback_eligible = True  # Immediately fail over to next eligible provider
    error_code = "PROVIDER_QUOTA_EXHAUSTED"


class ProviderUnavailableError(GatewayError):
    retryable = True
    fallback_eligible = True
    error_code = "PROVIDER_UNAVAILABLE"


class ProviderTimeoutError(GatewayError):
    retryable = True
    fallback_eligible = True
    error_code = "PROVIDER_TIMEOUT"


class ProviderConnectionError(GatewayError):
    retryable = True
    fallback_eligible = True
    error_code = "PROVIDER_CONNECTION_ERROR"


# --- Non-Retryable & Non-Fallback Configuration / Schema / Policy Errors ---

class InvalidCredentialsError(GatewayError):
    retryable = False
    fallback_eligible = False
    error_code = "INVALID_CREDENTIALS"


class InvalidRequestSchemaError(GatewayError):
    retryable = False
    fallback_eligible = False
    error_code = "INVALID_REQUEST_SCHEMA"


class InvalidModelError(GatewayError):
    retryable = False
    fallback_eligible = False
    error_code = "INVALID_MODEL_CONFIG"


class ContentPolicyError(GatewayError):
    retryable = False
    fallback_eligible = False
    error_code = "CONTENT_POLICY_REFUSAL"


class UnsupportedCapabilityError(GatewayError):
    retryable = False
    fallback_eligible = False
    error_code = "UNSUPPORTED_CAPABILITY"


class MalformedStructuredOutputError(GatewayError):
    retryable = True
    fallback_eligible = True
    error_code = "MALFORMED_STRUCTURED_OUTPUT"


class AllProvidersFailedError(GatewayError):
    retryable = False
    fallback_eligible = False
    error_code = "ALL_PROVIDERS_FAILED"
