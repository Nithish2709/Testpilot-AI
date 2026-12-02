"""Gateway data structures, capability descriptors, requests, responses, and telemetry."""

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class CostClassification(str, Enum):
    FREE = "free"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ModelConfig(BaseModel):
    """Configuration and declared capabilities for a specific provider model."""

    provider: str
    model_id: str
    enabled: bool = True
    priority: int = 1
    supports_structured_output: bool = True
    supports_tool_calling: bool = False
    supports_streaming: bool = True
    context_window: Optional[int] = None
    maximum_output_tokens: int = 4096
    cost_classification: CostClassification = CostClassification.LOW
    free_tier: bool = False


class LLMMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str


class LLMRequest(BaseModel):
    """Normalized internal LLM invocation request."""

    messages: List[LLMMessage]
    temperature: float = 0.2
    max_tokens: Optional[int] = 2048
    stream: bool = False
    requires_structured_output: bool = False
    requires_tool_calling: bool = False
    requires_streaming: bool = False
    tools: Optional[List[Dict[str, Any]]] = None
    response_format: Optional[Dict[str, Any]] = None
    agent_name: Optional[str] = None
    preferred_provider: Optional[str] = None
    preferred_model: Optional[str] = None


class TokenUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class LLMResponse(BaseModel):
    """Normalized response returned to AI agents regardless of underlying provider."""

    content: str
    provider: str
    model_id: str
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: float = 0.0
    fallback_used: bool = False
    attempts: int = 1
    parsed_output: Optional[Any] = None
    finish_reason: Optional[str] = None


class LLMStreamChunk(BaseModel):
    delta: str
    provider: str
    model_id: str
    done: bool = False


class ProviderHealthStatus(BaseModel):
    provider: str
    healthy: bool
    circuit_state: str
    configured: bool
    requests_total: int = 0
    requests_succeeded: int = 0
    requests_failed: int = 0
    rate_limit_events: int = 0
    fallback_count: int = 0
    avg_latency_ms: float = 0.0
    last_model_used: Optional[str] = None
    estimated_total_tokens: int = 0
    last_error_code: Optional[str] = None
