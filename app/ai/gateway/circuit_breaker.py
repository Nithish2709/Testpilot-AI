"""Per-provider circuit breaker and cooldown state management."""

import threading
import time
from enum import Enum
from typing import Dict


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Thread-safe circuit breaker with failure threshold and cooldown recovery."""

    def __init__(self, failure_threshold: int = 3, cooldown_seconds: float = 60.0) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self.cooldown_seconds = max(1.0, cooldown_seconds)
        self._lock = threading.Lock()
        self._failures: Dict[str, int] = {}
        self._state: Dict[str, CircuitState] = {}
        self._opened_at: Dict[str, float] = {}
        self._cooldown_until: Dict[str, float] = {}

    def get_state(self, provider: str) -> CircuitState:
        with self._lock:
            state = self._state.get(provider, CircuitState.CLOSED)
            if state == CircuitState.OPEN:
                opened_at = self._opened_at.get(provider, 0.0)
                if (time.monotonic() - opened_at) >= self.cooldown_seconds:
                    self._state[provider] = CircuitState.HALF_OPEN
                    return CircuitState.HALF_OPEN
            return state

    def is_available(self, provider: str) -> bool:
        with self._lock:
            cooldown_until = self._cooldown_until.get(provider, 0.0)
            if cooldown_until > time.monotonic():
                return False

        state = self.get_state(provider)
        return state in (CircuitState.CLOSED, CircuitState.HALF_OPEN)

    def record_success(self, provider: str) -> None:
        with self._lock:
            self._failures[provider] = 0
            self._state[provider] = CircuitState.CLOSED
            self._opened_at.pop(provider, None)
            self._cooldown_until.pop(provider, None)

    def record_failure(self, provider: str, retry_after_seconds: float | None = None) -> CircuitState:
        with self._lock:
            if retry_after_seconds and retry_after_seconds > 0:
                self._cooldown_until[provider] = time.monotonic() + retry_after_seconds

            current_state = self._state.get(provider, CircuitState.CLOSED)
            if current_state == CircuitState.HALF_OPEN:
                self._state[provider] = CircuitState.OPEN
                self._opened_at[provider] = time.monotonic()
                return CircuitState.OPEN

            count = self._failures.get(provider, 0) + 1
            self._failures[provider] = count
            if count >= self.failure_threshold:
                self._state[provider] = CircuitState.OPEN
                self._opened_at[provider] = time.monotonic()
                return CircuitState.OPEN
            return CircuitState.CLOSED

    def reset(self, provider: str | None = None) -> None:
        with self._lock:
            if provider is None:
                self._failures.clear()
                self._state.clear()
                self._opened_at.clear()
                self._cooldown_until.clear()
            else:
                self._failures.pop(provider, None)
                self._state.pop(provider, None)
                self._opened_at.pop(provider, None)
                self._cooldown_until.pop(provider, None)
