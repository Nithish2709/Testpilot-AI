"""Shared HTTP execution, response normalization, JSON extraction, and error translation for adapters."""

import json
import re
import time
from typing import Any, AsyncIterator, Callable, Dict, Optional, Type
import httpx
from pydantic import BaseModel, ValidationError
from app.ai.gateway.base import BaseProviderAdapter
from app.ai.gateway.exceptions import (
    ContentPolicyError,
    GatewayError,
    InvalidCredentialsError,
    InvalidModelError,
    InvalidRequestSchemaError,
    MalformedStructuredOutputError,
    ProviderConnectionError,
    ProviderQuotaExhaustedError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from app.ai.gateway.models import LLMMessage, LLMRequest, LLMResponse, LLMStreamChunk, ModelConfig, TokenUsage


def extract_json_payload(raw_text: str) -> Any:
    """Safely extract and parse JSON object/array from model text (including markdown fenced blocks)."""
    text = raw_text.strip()
    if not text:
        raise ValueError("Empty response content.")

    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start_obj = text.find("{")
        end_obj = text.rfind("}")
        if start_obj != -1 and end_obj > start_obj:
            return json.loads(text[start_obj : end_obj + 1])
        raise


def parse_retry_after(headers: httpx.Headers) -> Optional[float]:
    val = headers.get("retry-after") or headers.get("Retry-After")
    if not val:
        return None
    try:
        return max(0.0, float(val.strip()))
    except ValueError:
        return None


def translate_http_error(
    provider: str,
    model_id: str,
    status_code: int,
    body_text: str,
    headers: httpx.Headers,
) -> GatewayError:
    """Translate provider HTTP error codes/bodies into standardized GatewayError subclasses."""
    lower = body_text.lower()
    retry_after = parse_retry_after(headers)

    if status_code in (401, 403):
        return InvalidCredentialsError(
            f"Authentication failed for provider '{provider}'.",
            provider=provider,
            model_id=model_id,
            status_code=status_code,
        )

    if status_code == 429 or "rate_limit" in lower or "rate limit" in lower:
        if any(term in lower for term in ("insufficient_quota", "quota", "credits", "billing", "exceeded your current quota")):
            return ProviderQuotaExhaustedError(
                f"Provider '{provider}' quota exhausted.",
                provider=provider,
                model_id=model_id,
                status_code=status_code,
                retry_after_seconds=retry_after,
            )
        return ProviderRateLimitError(
            f"Provider '{provider}' rate limit hit.",
            provider=provider,
            model_id=model_id,
            status_code=status_code,
            retry_after_seconds=retry_after,
        )

    if status_code == 404 or "model_not_found" in lower or "does not exist" in lower or "unknown model" in lower:
        return InvalidModelError(
            f"Invalid or unavailable model identifier '{model_id}' for provider '{provider}'.",
            provider=provider,
            model_id=model_id,
            status_code=status_code,
        )

    if status_code in (400, 422):
        if any(term in lower for term in ("content_filter", "content_policy", "safety", "refusal", "moderated")):
            return ContentPolicyError(
                f"Request blocked by provider '{provider}' content policy.",
                provider=provider,
                model_id=model_id,
                status_code=status_code,
            )
        return InvalidRequestSchemaError(
            f"Invalid request schema sent to provider '{provider}': {body_text[:200]}",
            provider=provider,
            model_id=model_id,
            status_code=status_code,
        )

    if status_code >= 500 or status_code in (408, 502, 503, 504):
        return ProviderUnavailableError(
            f"Provider '{provider}' returned temporary server error HTTP {status_code}.",
            provider=provider,
            model_id=model_id,
            status_code=status_code,
            retry_after_seconds=retry_after,
        )

    return ProviderUnavailableError(
        f"Provider '{provider}' returned unexpected HTTP {status_code}.",
        provider=provider,
        model_id=model_id,
        status_code=status_code,
    )


class HTTPChatAdapter(BaseProviderAdapter):
    """Reusable HTTP chat completions adapter base for OpenRouter, Groq, and Sarvam AI."""

    def __init__(
        self,
        provider_name: str,
        base_url: str,
        api_key: Optional[str],
        models: Dict[str, ModelConfig],
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.provider_name = provider_name
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._models = models
        self._transport = transport

    def is_configured(self) -> bool:
        return bool(self._api_key and self._api_key.strip())

    def get_model_capabilities(self, model_id: str) -> Optional[ModelConfig]:
        return self._models.get(model_id)

    def list_models(self) -> Dict[str, ModelConfig]:
        return dict(self._models)

    def _build_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    def _build_payload(self, request: LLMRequest, model_config: ModelConfig) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": model_config.model_id,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "temperature": request.temperature,
            "max_tokens": min(request.max_tokens or model_config.maximum_output_tokens, model_config.maximum_output_tokens),
            "stream": False,
        }
        if request.response_format and model_config.supports_structured_output:
            payload["response_format"] = request.response_format
        if request.tools and model_config.supports_tool_calling:
            payload["tools"] = request.tools
        return payload

    def _endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"

    async def _post(self, payload: Dict[str, Any], model_id: str, timeout: float) -> Dict[str, Any]:
        if not self.is_configured():
            raise InvalidCredentialsError(
                f"API key missing for provider '{self.provider_name}'.",
                provider=self.provider_name,
                model_id=model_id,
            )

        client_kwargs: Dict[str, Any] = {"timeout": timeout}
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                response = await client.post(
                    self._endpoint(),
                    headers=self._build_headers(),
                    json=payload,
                )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                f"Timeout waiting for provider '{self.provider_name}'.",
                provider=self.provider_name,
                model_id=model_id,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError(
                f"Connection error talking to provider '{self.provider_name}'.",
                provider=self.provider_name,
                model_id=model_id,
            ) from exc

        if response.status_code >= 400:
            raise translate_http_error(
                provider=self.provider_name,
                model_id=model_id,
                status_code=response.status_code,
                body_text=response.text,
                headers=response.headers,
            )

        return response.json()

    async def generate(self, request: LLMRequest, model_config: ModelConfig, timeout: float) -> LLMResponse:
        start = time.perf_counter()
        payload = self._build_payload(request, model_config)
        data = await self._post(payload, model_config.model_id, timeout)
        latency_ms = (time.perf_counter() - start) * 1000.0

        choices = data.get("choices") or []
        if not choices:
            raise ProviderUnavailableError(
                f"Provider '{self.provider_name}' returned no completion choices.",
                provider=self.provider_name,
                model_id=model_config.model_id,
            )

        first = choices[0]
        content = (first.get("message") or {}).get("content") or ""
        usage_raw = data.get("usage") or {}
        usage = TokenUsage(
            prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
            completion_tokens=int(usage_raw.get("completion_tokens") or 0),
            total_tokens=int(usage_raw.get("total_tokens") or 0),
        )
        return LLMResponse(
            content=content,
            provider=self.provider_name,
            model_id=data.get("model") or model_config.model_id,
            usage=usage,
            latency_ms=round(latency_ms, 2),
            finish_reason=first.get("finish_reason"),
        )

    async def generate_structured(
        self,
        request: LLMRequest,
        response_model: Type[BaseModel],
        model_config: ModelConfig,
        timeout: float,
    ) -> LLMResponse:
        schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=True)
        instruction = (
            "Respond ONLY with valid JSON conforming strictly to this JSON schema (no markdown commentary outside JSON): "
            f"{schema_json}"
        )
        augmented_messages = [LLMMessage(role="system", content=instruction)] + list(request.messages)
        structured_req = request.model_copy(
            update={
                "messages": augmented_messages,
                "response_format": {"type": "json_object"} if model_config.supports_structured_output else None,
            }
        )
        resp = await self.generate(structured_req, model_config, timeout)
        try:
            parsed_json = extract_json_payload(resp.content)
            validated = response_model.model_validate(parsed_json)
        except (ValueError, json.JSONDecodeError, ValidationError) as exc:
            raise MalformedStructuredOutputError(
                f"Provider '{self.provider_name}' returned malformed structured output: {type(exc).__name__}",
                provider=self.provider_name,
                model_id=model_config.model_id,
            ) from exc

        resp.parsed_output = validated.model_dump()
        return resp

    async def stream(
        self, request: LLMRequest, model_config: ModelConfig, timeout: float
    ) -> AsyncIterator[LLMStreamChunk]:
        resp = await self.generate(request, model_config, timeout)
        yield LLMStreamChunk(
            delta=resp.content,
            provider=self.provider_name,
            model_id=resp.model_id,
            done=True,
        )

    async def health_check(self) -> bool:
        return self.is_configured()
