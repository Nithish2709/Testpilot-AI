"""Central Multi-Provider AI Gateway with capability routing, retries, circuit breaker, and telemetry."""

import asyncio
import random
import threading
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple, Type
from pydantic import BaseModel
from app.ai.gateway.adapters.groq import GroqAdapter
from app.ai.gateway.adapters.openrouter import OpenRouterAdapter
from app.ai.gateway.adapters.sarvam import SarvamAdapter
from app.ai.gateway.base import BaseProviderAdapter
from app.ai.gateway.circuit_breaker import CircuitBreaker, CircuitState
from app.ai.gateway.exceptions import (
    AllProvidersFailedError,
    GatewayError,
    ProviderRateLimitError,
    UnsupportedCapabilityError,
)
from app.ai.gateway.models import (
    LLMRequest,
    LLMResponse,
    LLMStreamChunk,
    ModelConfig,
    ProviderHealthStatus,
)
from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger("ai_gateway")


class _ProviderMetrics:
    def __init__(self) -> None:
        self.requests_total: int = 0
        self.requests_succeeded: int = 0
        self.requests_failed: int = 0
        self.rate_limit_events: int = 0
        self.fallback_count: int = 0
        self.total_latency_ms: float = 0.0
        self.last_model_used: Optional[str] = None
        self.estimated_total_tokens: int = 0
        self.last_error_code: Optional[str] = None


class AIGateway:
    """
    Provider-independent LLM Gateway used by all seven TestPilot AI agents.

    Supports dynamic provider ordering, per-model capabilities, automatic fallback on
    transient/rate-limit/quota failures, exponential backoff with jitter, circuit breaking,
    bounded execution duration, and safe provider telemetry.
    """

    def __init__(
        self,
        settings: Optional[Settings] = None,
        adapters: Optional[Dict[str, BaseProviderAdapter]] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.adapters: Dict[str, BaseProviderAdapter] = adapters or {
            "openrouter": OpenRouterAdapter(self.settings),
            "groq": GroqAdapter(self.settings),
            "sarvam": SarvamAdapter(self.settings),
        }
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=self.settings.ai_circuit_breaker_threshold,
            cooldown_seconds=self.settings.ai_circuit_breaker_cooldown_seconds,
        )
        self._metrics_lock = threading.Lock()
        self._metrics: Dict[str, _ProviderMetrics] = {name: _ProviderMetrics() for name in self.adapters}

    def register_adapter(self, provider_name: str, adapter: BaseProviderAdapter) -> None:
        """Register or override a provider adapter without altering agent code."""
        key = provider_name.strip().lower()
        self.adapters[key] = adapter
        with self._metrics_lock:
            self._metrics.setdefault(key, _ProviderMetrics())

    def _get_provider_sequence(self, request: LLMRequest) -> List[str]:
        configured_order = self.settings.ai_provider_order_list
        order: List[str] = []

        if request.preferred_provider:
            pref = request.preferred_provider.strip().lower()
            if pref in self.adapters:
                order.append(pref)

        for p in configured_order:
            if p in self.adapters and p not in order:
                order.append(p)

        for p in self.adapters:
            if p not in order:
                order.append(p)

        if not self.settings.ai_fallback_enabled:
            return order[:1]
        return order

    def _select_candidates(
        self,
        request: LLMRequest,
        strict_structured: bool = True,
    ) -> List[Tuple[BaseProviderAdapter, ModelConfig]]:
        """Select eligible (adapter, model_config) pairs matching required capabilities and configuration."""
        candidates: List[Tuple[BaseProviderAdapter, ModelConfig]] = []
        any_configured_provider = False
        incompatible_found = False

        for provider_name in self._get_provider_sequence(request):
            adapter = self.adapters.get(provider_name)
            if adapter is None or not adapter.is_configured():
                continue
            any_configured_provider = True

            if not self.circuit_breaker.is_available(provider_name):
                continue

            models = list(adapter.list_models().values())
            models.sort(key=lambda m: m.priority)

            if request.preferred_model and (
                not request.preferred_provider or request.preferred_provider.lower() == provider_name
            ):
                preferred = [m for m in models if m.model_id == request.preferred_model]
                others = [m for m in models if m.model_id != request.preferred_model]
                models = preferred + others

            for model_cfg in models:
                if not model_cfg.enabled:
                    continue
                if request.requires_tool_calling and not model_cfg.supports_tool_calling:
                    incompatible_found = True
                    continue
                if request.requires_streaming and not model_cfg.supports_streaming:
                    incompatible_found = True
                    continue
                if request.requires_structured_output and strict_structured and not model_cfg.supports_structured_output:
                    incompatible_found = True
                    continue
                candidates.append((adapter, model_cfg))

        if not candidates and any_configured_provider and incompatible_found:
            raise UnsupportedCapabilityError(
                "No available enabled model supports all requested capabilities (structured output / tools / streaming)."
            )
        return candidates

    def _record_attempt_start(self, provider: str) -> None:
        with self._metrics_lock:
            m = self._metrics.setdefault(provider, _ProviderMetrics())
            m.requests_total += 1

    def _record_success(self, provider: str, resp: LLMResponse, fallback_used: bool) -> None:
        self.circuit_breaker.record_success(provider)
        with self._metrics_lock:
            m = self._metrics.setdefault(provider, _ProviderMetrics())
            m.requests_succeeded += 1
            m.total_latency_ms += resp.latency_ms
            m.last_model_used = resp.model_id
            m.estimated_total_tokens += resp.usage.total_tokens
            if fallback_used:
                m.fallback_count += 1

    def _record_failure(self, provider: str, exc: GatewayError, trip_breaker: bool = False) -> None:
        with self._metrics_lock:
            m = self._metrics.setdefault(provider, _ProviderMetrics())
            m.requests_failed += 1
            m.last_error_code = exc.error_code
            if isinstance(exc, ProviderRateLimitError):
                m.rate_limit_events += 1

        if trip_breaker and exc.fallback_eligible:
            self.circuit_breaker.record_failure(provider, retry_after_seconds=exc.retry_after_seconds)

    def _compute_backoff(self, attempt: int, retry_after: Optional[float], remaining_budget: float) -> float:
        if retry_after is not None and retry_after > 0:
            delay = min(retry_after, self.settings.ai_retry_max_delay)
        else:
            exp = self.settings.ai_retry_base_delay * (2 ** attempt)
            jitter = random.uniform(0.0, 0.25 * exp)
            delay = min(self.settings.ai_retry_max_delay, exp + jitter)
        return max(0.0, min(delay, max(0.0, remaining_budget - 0.05)))

    async def _execute_with_routing(
        self,
        request: LLMRequest,
        invoker_fn,
        strict_structured: bool = True,
    ) -> LLMResponse:
        candidates = self._select_candidates(request, strict_structured=strict_structured)
        if not candidates:
            raise AllProvidersFailedError(
                "No eligible AI providers are currently configured and available (all unconfigured or circuit-open)."
            )

        deadline = time.monotonic() + self.settings.ai_total_request_timeout
        total_attempts = 0
        primary_provider = candidates[0][0].provider_name
        last_error: Optional[GatewayError] = None
        seen_providers_failed = set()

        for adapter, model_cfg in candidates:
            provider = adapter.provider_name
            if provider in seen_providers_failed:
                # Already exhausted retries for this provider on a transient failure
                continue

            max_retries = max(0, self.settings.ai_max_retries)
            for attempt in range(max_retries + 1):
                remaining_budget = deadline - time.monotonic()
                if remaining_budget <= 0.05:
                    raise AllProvidersFailedError(
                        "Total AI gateway request timeout exceeded across providers."
                    )

                call_timeout = min(self.settings.ai_provider_timeout, remaining_budget)
                total_attempts += 1
                self._record_attempt_start(provider)

                try:
                    resp: LLMResponse = await invoker_fn(adapter, model_cfg, call_timeout)
                    is_fallback = provider != primary_provider
                    resp.fallback_used = is_fallback
                    resp.attempts = total_attempts
                    self._record_success(provider, resp, fallback_used=is_fallback)
                    logger.info(
                        "ai_gateway_success",
                        provider=provider,
                        model_id=resp.model_id,
                        latency_ms=resp.latency_ms,
                        fallback_used=is_fallback,
                        attempts=total_attempts,
                        agent=request.agent_name,
                    )
                    return resp
                except GatewayError as exc:
                    last_error = exc
                    logger.warning(
                        "ai_gateway_attempt_failed",
                        provider=provider,
                        model_id=model_cfg.model_id,
                        error_code=exc.error_code,
                        retryable=exc.retryable,
                        fallback_eligible=exc.fallback_eligible,
                        attempt=attempt + 1,
                        agent=request.agent_name,
                    )

                    # Do NOT fall back on invalid credentials, invalid config/model, policy refusal, or bad request schema
                    if not exc.fallback_eligible:
                        self._record_failure(provider, exc, trip_breaker=False)
                        raise exc

                    if exc.retryable and attempt < max_retries:
                        self._record_failure(provider, exc, trip_breaker=False)
                        sleep_s = self._compute_backoff(
                            attempt,
                            exc.retry_after_seconds,
                            deadline - time.monotonic(),
                        )
                        if sleep_s > 0:
                            await asyncio.sleep(sleep_s)
                        continue

                    self._record_failure(provider, exc, trip_breaker=True)
                    seen_providers_failed.add(provider)
                    break

            if not self.settings.ai_fallback_enabled:
                break

        raise AllProvidersFailedError(
            f"All eligible AI providers failed. Last error: {last_error.message if last_error else 'unknown'}"
        )

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Generate a normalized text response using configured routing, retries, and fallback."""

        async def _call(adapter: BaseProviderAdapter, model_cfg: ModelConfig, timeout: float) -> LLMResponse:
            return await adapter.generate(request, model_cfg, timeout)

        return await self._execute_with_routing(request, _call, strict_structured=True)

    async def generate_structured(
        self,
        request: LLMRequest,
        response_model: Type[BaseModel],
        strict_capabilities: bool = False,
    ) -> LLMResponse:
        """
        Generate and Pydantic-validate a structured response.

        Prioritizes models with native structured output support. Unless `strict_capabilities=True`,
        if all native models fail or are absent, safely adapts prompt-level JSON formatting with strict
        Pydantic schema verification on fallback providers (e.g., Sarvam).
        """
        structured_req = request.model_copy(update={"requires_structured_output": True})

        async def _call(adapter: BaseProviderAdapter, model_cfg: ModelConfig, timeout: float) -> LLMResponse:
            return await adapter.generate_structured(structured_req, response_model, model_cfg, timeout)

        try:
            return await self._execute_with_routing(structured_req, _call, strict_structured=True)
        except (AllProvidersFailedError, UnsupportedCapabilityError):
            if strict_capabilities or not self.settings.ai_fallback_enabled:
                raise
            # Safely attempt prompt-adapted structured generation across fallback providers (e.g. Sarvam)
            return await self._execute_with_routing(structured_req, _call, strict_structured=False)

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamChunk]:
        """Stream chunks from an eligible streaming-capable provider model."""
        stream_req = request.model_copy(update={"requires_streaming": True, "stream": True})
        candidates = self._select_candidates(stream_req, strict_structured=True)
        if not candidates:
            raise AllProvidersFailedError("No streaming-capable AI providers are available.")

        last_exc: Optional[GatewayError] = None
        for adapter, model_cfg in candidates:
            try:
                async for chunk in adapter.stream(stream_req, model_cfg, self.settings.ai_provider_timeout):
                    yield chunk
                return
            except GatewayError as exc:
                self._record_failure(adapter.provider_name, exc)
                last_exc = exc
                if not exc.fallback_eligible or not self.settings.ai_fallback_enabled:
                    raise
        raise AllProvidersFailedError(
            f"All streaming providers failed: {last_exc.message if last_exc else 'unknown'}"
        )

    def get_model_capabilities(self, provider: str, model_id: str) -> Optional[ModelConfig]:
        adapter = self.adapters.get(provider.lower())
        if not adapter:
            return None
        return adapter.get_model_capabilities(model_id)

    async def get_health_telemetry(self) -> List[ProviderHealthStatus]:
        """Return safe provider health & telemetry without exposing API keys or prompt contents."""
        statuses: List[ProviderHealthStatus] = []
        for provider, adapter in self.adapters.items():
            configured = adapter.is_configured()
            circuit_state = self.circuit_breaker.get_state(provider)
            reachable = await adapter.health_check() if configured else False
            with self._metrics_lock:
                m = self._metrics.get(provider, _ProviderMetrics())
                avg_lat = round(m.total_latency_ms / m.requests_succeeded, 2) if m.requests_succeeded else 0.0
                statuses.append(
                    ProviderHealthStatus(
                        provider=provider,
                        healthy=bool(configured and reachable and circuit_state != CircuitState.OPEN),
                        circuit_state=circuit_state.value,
                        configured=configured,
                        requests_total=m.requests_total,
                        requests_succeeded=m.requests_succeeded,
                        requests_failed=m.requests_failed,
                        rate_limit_events=m.rate_limit_events,
                        fallback_count=m.fallback_count,
                        avg_latency_ms=avg_lat,
                        last_model_used=m.last_model_used,
                        estimated_total_tokens=m.estimated_total_tokens,
                        last_error_code=m.last_error_code,
                    )
                )
        return statuses


_gateway_instance: Optional[AIGateway] = None


def get_ai_gateway() -> AIGateway:
    global _gateway_instance
    if _gateway_instance is None:
        _gateway_instance = AIGateway()
    return _gateway_instance


def reset_ai_gateway(gateway: Optional[AIGateway] = None) -> None:
    """Replace or clear global gateway instance (useful for testing/configuration reload)."""
    global _gateway_instance
    _gateway_instance = gateway
