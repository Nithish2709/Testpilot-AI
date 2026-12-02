"""Groq provider adapter (with Groq-specific OpenAI parameter sanitization)."""

from typing import Any, Dict, Optional
import httpx
from app.ai.gateway.adapters.http_base import HTTPChatAdapter
from app.ai.gateway.models import CostClassification, LLMRequest, ModelConfig
from app.core.config import Settings


class GroqAdapter(HTTPChatAdapter):
    """Adapter for Groq's OpenAI-compatible inference API."""

    def __init__(self, settings: Settings, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        primary_model = settings.groq_model
        models: Dict[str, ModelConfig] = {
            primary_model: ModelConfig(
                provider="groq",
                model_id=primary_model,
                enabled=True,
                priority=1,
                supports_structured_output=True,
                supports_tool_calling=True,
                supports_streaming=True,
                context_window=128000,
                maximum_output_tokens=4096,
                cost_classification=CostClassification.LOW,
                free_tier=True,
            ),
            "llama-3.1-8b-instant": ModelConfig(
                provider="groq",
                model_id="llama-3.1-8b-instant",
                enabled=True,
                priority=2,
                supports_structured_output=True,
                supports_tool_calling=True,
                supports_streaming=True,
                context_window=128000,
                maximum_output_tokens=4096,
                cost_classification=CostClassification.FREE,
                free_tier=True,
            ),
        }
        super().__init__(
            provider_name="groq",
            base_url=settings.groq_base_url,
            api_key=settings.groq_api_key,
            models=models,
            transport=transport,
        )

    def _build_payload(self, request: LLMRequest, model_config: ModelConfig) -> Dict[str, Any]:
        payload = super()._build_payload(request, model_config)
        # Per Groq official docs: sanitize unsupported fields and ensure n=1
        for disallowed in ("logprobs", "top_logprobs", "logit_bias"):
            payload.pop(disallowed, None)
        for msg in payload.get("messages", []):
            msg.pop("name", None)
        return payload
