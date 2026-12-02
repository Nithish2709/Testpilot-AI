"""Sarvam AI provider adapter aligned with official Sarvam Chat Completions API."""

from typing import Any, Dict, Optional
import httpx
from app.ai.gateway.adapters.http_base import HTTPChatAdapter
from app.ai.gateway.models import CostClassification, LLMRequest, ModelConfig
from app.core.config import Settings


class SarvamAdapter(HTTPChatAdapter):
    """
    Adapter for Sarvam AI Chat Completions API (https://api.sarvam.ai/v1/chat/completions).

    Uses Sarvam's 'api-subscription-key' authentication header and omits unsupported
    OpenAI-only fields such as native 'tools' or 'response_format' on V1 native models.
    """

    def __init__(self, settings: Settings, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        primary_model = settings.sarvam_model
        models: Dict[str, ModelConfig] = {
            primary_model: ModelConfig(
                provider="sarvam",
                model_id=primary_model,
                enabled=True,
                priority=1,
                # Native Sarvam V1 does not guarantee OpenAI json_schema / tool calling; handled safely via JSON prompt fallback
                supports_structured_output=False,
                supports_tool_calling=False,
                supports_streaming=True,
                context_window=32768,
                maximum_output_tokens=2048,
                cost_classification=CostClassification.LOW,
                free_tier=False,
            ),
            "sarvam-105b-conversations": ModelConfig(
                provider="sarvam",
                model_id="sarvam-105b-conversations",
                enabled=True,
                priority=2,
                supports_structured_output=False,
                supports_tool_calling=False,
                supports_streaming=True,
                context_window=32768,
                maximum_output_tokens=2048,
                cost_classification=CostClassification.LOW,
                free_tier=False,
            ),
        }
        super().__init__(
            provider_name="sarvam",
            base_url=settings.sarvam_base_url,
            api_key=settings.sarvam_api_key,
            models=models,
            transport=transport,
        )

    def _build_headers(self) -> Dict[str, str]:
        return {
            "api-subscription-key": str(self._api_key or ""),
            "Content-Type": "application/json",
        }

    def _build_payload(self, request: LLMRequest, model_config: ModelConfig) -> Dict[str, Any]:
        # Only transmit parameters officially supported by Sarvam Chat Completions
        return {
            "model": model_config.model_id,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "temperature": request.temperature,
            "max_tokens": min(request.max_tokens or model_config.maximum_output_tokens, model_config.maximum_output_tokens),
            "stream": False,
        }
