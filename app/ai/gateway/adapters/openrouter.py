"""OpenRouter provider adapter."""

from typing import Dict, Optional
import httpx
from app.ai.gateway.adapters.http_base import HTTPChatAdapter
from app.ai.gateway.models import CostClassification, ModelConfig
from app.core.config import Settings


class OpenRouterAdapter(HTTPChatAdapter):
    """Adapter for OpenRouter unified chat completions API."""

    def __init__(self, settings: Settings, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        primary_model = settings.openrouter_model
        models: Dict[str, ModelConfig] = {
            primary_model: ModelConfig(
                provider="openrouter",
                model_id=primary_model,
                enabled=True,
                priority=1,
                supports_structured_output=True,
                supports_tool_calling=True,
                supports_streaming=True,
                context_window=128000,
                maximum_output_tokens=4096,
                cost_classification=CostClassification.FREE if ":free" in primary_model else CostClassification.LOW,
                free_tier=":free" in primary_model,
            ),
            "mistralai/mistral-7b-instruct:free": ModelConfig(
                provider="openrouter",
                model_id="mistralai/mistral-7b-instruct:free",
                enabled=True,
                priority=2,
                supports_structured_output=False,
                supports_tool_calling=False,
                supports_streaming=True,
                context_window=32768,
                maximum_output_tokens=2048,
                cost_classification=CostClassification.FREE,
                free_tier=True,
            ),
        }
        super().__init__(
            provider_name="openrouter",
            base_url=settings.openrouter_base_url,
            api_key=settings.openrouter_api_key,
            models=models,
            transport=transport,
        )

    def _build_headers(self) -> Dict[str, str]:
        headers = super()._build_headers()
        headers["HTTP-Referer"] = "https://testpilot.local"
        headers["X-Title"] = "TestPilot AI"
        return headers
