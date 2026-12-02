"""Abstract base adapter interface for all AI model providers."""

from abc import ABC, abstractmethod
from typing import AsyncIterator, Dict, Optional, Type
from pydantic import BaseModel
from app.ai.gateway.models import LLMRequest, LLMResponse, LLMStreamChunk, ModelConfig


class BaseProviderAdapter(ABC):
    """Common provider adapter contract implemented by OpenRouter, Groq, Sarvam AI, and future providers."""

    provider_name: str

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True when required credentials for this provider are present."""

    @abstractmethod
    def get_model_capabilities(self, model_id: str) -> Optional[ModelConfig]:
        """Return capability metadata for a given model ID, or None if not registered."""

    @abstractmethod
    def list_models(self) -> Dict[str, ModelConfig]:
        """Return all registered models and their capabilities for this provider."""

    @abstractmethod
    async def generate(self, request: LLMRequest, model_config: ModelConfig, timeout: float) -> LLMResponse:
        """Execute a standard text generation request and return a normalized response."""

    @abstractmethod
    async def generate_structured(
        self,
        request: LLMRequest,
        response_model: Type[BaseModel],
        model_config: ModelConfig,
        timeout: float,
    ) -> LLMResponse:
        """Execute a generation request validated against a Pydantic response schema."""

    @abstractmethod
    async def stream(
        self, request: LLMRequest, model_config: ModelConfig, timeout: float
    ) -> AsyncIterator[LLMStreamChunk]:
        """Stream partial response chunks when supported by the provider and model."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if the provider is configured and reachable."""
