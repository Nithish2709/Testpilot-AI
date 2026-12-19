"""Shared Redis-backed cache, rate limiter, token blocklist, idempotency, and job store."""

from datetime import datetime, timezone
import json
import threading
import time
from typing import Any, Dict, Optional, Tuple
import uuid
import redis
from app.core.config import get_settings

_LUA_RELEASE_LOCK = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
else
    return 0
end
"""

_LUA_RENEW_LOCK = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('EXPIRE', KEYS[1], ARGV[2])
else
    return 0
end
"""


class CacheBackend:
    """Thread-safe cache wrapping Redis with bounded reconnection and optional in-memory fallback."""

    def __init__(self, redis_url: Optional[str] = None, reconnect_interval_seconds: float = 5.0) -> None:
        settings = get_settings()
        self._redis_url = redis_url or settings.redis_url
        self._reconnect_interval_seconds = max(0.0, float(reconnect_interval_seconds))
        self._lock = threading.Lock()
        self._memory: Dict[str, Tuple[Any, Optional[float]]] = {}
        self._client: Optional[redis.Redis] = None
        self._redis_available: Optional[bool] = None
        self._redis_retry_after: float = 0.0

    def _mark_redis_unavailable(self) -> None:
        self._redis_available = False
        self._client = None
        self._redis_retry_after = time.monotonic() + self._reconnect_interval_seconds

    def _get_redis(self) -> Optional[redis.Redis]:
        if self._redis_available is False:
            if time.monotonic() < self._redis_retry_after:
                return None
            # Cooldown elapsed: attempt reconnection
            self._redis_available = None
        if self._client is None:
            try:
                client = redis.Redis.from_url(
                    self._redis_url,
                    socket_connect_timeout=0.3,
                    socket_timeout=0.5,
                    decode_responses=True,
                )
                client.ping()
                self._client = client
                self._redis_available = True
                self._redis_retry_after = 0.0
            except Exception:
                self._mark_redis_unavailable()
                return None
        return self._client

    def is_redis_connected(self) -> bool:
        """Return True when backed by a live Redis connection (False when disconnected/fallback)."""
        return self._get_redis() is not None

    def reset_memory(self) -> None:
        """Reset in-memory store (used in tests)."""
        with self._lock:
            self._memory.clear()

    def _purge_expired(self, key: str) -> None:
        item = self._memory.get(key)
        if item and item[1] is not None and time.time() > item[1]:
            del self._memory[key]

    def set(self, key: str, value: str, ttl_seconds: Optional[int] = None) -> None:
        client = self._get_redis()
        if client is not None:
            try:
                client.set(key, value, ex=ttl_seconds)
                return
            except Exception:
                self._mark_redis_unavailable()

        with self._lock:
            expires_at = time.time() + ttl_seconds if ttl_seconds else None
            self._memory[key] = (value, expires_at)

    def get(self, key: str) -> Optional[str]:
        client = self._get_redis()
        if client is not None:
            try:
                return client.get(key)
            except Exception:
                self._mark_redis_unavailable()

        with self._lock:
            self._purge_expired(key)
            item = self._memory.get(key)
            return item[0] if item else None

    def exists(self, key: str) -> bool:
        return self.get(key) is not None

    def delete(self, key: str) -> None:
        client = self._get_redis()
        if client is not None:
            try:
                client.delete(key)
                return
            except Exception:
                self._mark_redis_unavailable()

        with self._lock:
            self._memory.pop(key, None)

    def acquire_lock(
        self,
        key: str,
        ttl_seconds: int = 300,
        *,
        require_distributed: bool = False,
    ) -> Optional[str]:
        """
        Acquire a short-lived exclusive lock with a globally unique ownership token.

        When require_distributed=True, raises RuntimeError if Redis is unavailable instead of
        silently falling back to process-local in-memory locking.
        """
        token = f"{time.time():.6f}:{uuid.uuid4().hex}"
        ttl = max(1, int(ttl_seconds))
        client = self._get_redis()
        if client is not None:
            try:
                acquired = client.set(key, token, nx=True, ex=ttl)
                return token if acquired else None
            except Exception as exc:
                self._mark_redis_unavailable()
                if require_distributed:
                    raise RuntimeError("Distributed Redis lock backend unavailable.") from exc
        elif require_distributed:
            raise RuntimeError("Distributed Redis lock backend unavailable.")

        now = time.time()
        with self._lock:
            self._purge_expired(key)
            if key in self._memory:
                return None
            self._memory[key] = (token, now + ttl)
            return token

    def get_lock_owner(self, key: str) -> Optional[str]:
        """Return the current lock owner token if the lock exists and is unexpired."""
        return self.get(key)

    def get_lock_ttl(self, key: str) -> Optional[int]:
        """Return remaining TTL in seconds for a lock key, or None if missing/no expiry."""
        client = self._get_redis()
        if client is not None:
            try:
                ttl = client.ttl(key)
                if ttl is None or ttl < 0:
                    return None
                return int(ttl)
            except Exception:
                self._mark_redis_unavailable()

        with self._lock:
            self._purge_expired(key)
            item = self._memory.get(key)
            if item is None or item[1] is None:
                return None
            return max(0, int(item[1] - time.time()))

    def renew_lock(self, key: str, token: str, ttl_seconds: int = 300) -> bool:
        """Atomically extend a lock's TTL only if still owned by token."""
        ttl = max(1, int(ttl_seconds))
        client = self._get_redis()
        if client is not None:
            try:
                renewed = client.eval(_LUA_RENEW_LOCK, 1, key, token, str(ttl))
                return bool(renewed)
            except Exception:
                self._mark_redis_unavailable()

        now = time.time()
        with self._lock:
            self._purge_expired(key)
            item = self._memory.get(key)
            if item and item[0] == token:
                self._memory[key] = (token, now + ttl)
                return True
            return False

    def release_lock(self, key: str, token: str) -> bool:
        """Atomically release a lock only if held by the matching ownership token."""
        client = self._get_redis()
        if client is not None:
            try:
                deleted = client.eval(_LUA_RELEASE_LOCK, 1, key, token)
                return bool(deleted)
            except Exception:
                self._mark_redis_unavailable()

        with self._lock:
            self._purge_expired(key)
            item = self._memory.get(key)
            if item and item[0] == token:
                self._memory.pop(key, None)
                return True
            return False

    # ------------------------------------------------------------------
    # Cross-process cancellation signals (scoped by test_run_id/execution_id)
    # ------------------------------------------------------------------

    @staticmethod
    def _cancel_signal_key(test_run_id: str) -> str:
        return f"cancel:test_run:{test_run_id}"

    def request_cancellation(
        self,
        test_run_id: str,
        *,
        execution_id: Optional[str] = None,
        actor_id: str = "system",
        ttl_seconds: int = 3600,
        require_distributed: bool = False,
    ) -> bool:
        """
        Publish a bounded-TTL cross-process cancellation signal for test_run_id.

        Returns True when stored in live Redis (distributed delivery confirmed), False when
        stored only in process-local fallback memory. Raises RuntimeError if
        require_distributed=True and Redis is unavailable.
        """
        key = self._cancel_signal_key(str(test_run_id))
        ttl = max(1, int(ttl_seconds))
        payload = json.dumps(
            {
                "test_run_id": str(test_run_id),
                "execution_id": str(execution_id) if execution_id else None,
                "actor_id": str(actor_id),
                "requested_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        client = self._get_redis()
        if client is not None:
            try:
                client.set(key, payload, ex=ttl)
                return True
            except Exception as exc:
                self._mark_redis_unavailable()
                if require_distributed:
                    raise RuntimeError("Distributed Redis unavailable; remote cancellation signal not sent.") from exc
        elif require_distributed:
            raise RuntimeError("Distributed Redis unavailable; remote cancellation signal not sent.")

        with self._lock:
            self._memory[key] = (payload, time.time() + ttl)
        return False

    def get_cancellation_signal(self, test_run_id: str) -> Optional[Dict[str, Any]]:
        """Return the active cancellation signal payload for test_run_id, or None."""
        raw = self.get(self._cancel_signal_key(str(test_run_id)))
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except (ValueError, TypeError):
            return None

    def is_cancellation_requested(
        self,
        test_run_id: str,
        *,
        execution_id: Optional[str] = None,
    ) -> bool:
        """
        Return True if a matching cancellation signal exists.

        Signals scoped to a different execution_id are ignored so stale signals never cancel
        a subsequent execution.
        """
        signal = self.get_cancellation_signal(test_run_id)
        if signal is None:
            return False
        sig_exec = signal.get("execution_id")
        if sig_exec and execution_id and str(sig_exec) != str(execution_id):
            return False
        return True

    def clear_cancellation_signal(
        self,
        test_run_id: str,
        *,
        execution_id: Optional[str] = None,
    ) -> bool:
        """Clear a cancellation signal only if it matches execution_id (when provided)."""
        key = self._cancel_signal_key(str(test_run_id))
        if execution_id is None:
            self.delete(key)
            return True
        signal = self.get_cancellation_signal(test_run_id)
        if signal is None:
            return False
        sig_exec = signal.get("execution_id")
        if sig_exec and str(sig_exec) != str(execution_id):
            return False
        self.delete(key)
        return True

    def incr_with_window(self, key: str, window_seconds: int) -> Tuple[int, int]:
        """Atomically increment a counter within a fixed window. Returns (count, ttl_remaining)."""
        client = self._get_redis()
        if client is not None:
            try:
                pipe = client.pipeline()
                pipe.incr(key)
                pipe.ttl(key)
                count, ttl = pipe.execute()
                if ttl is None or ttl < 0:
                    client.expire(key, window_seconds)
                    ttl = window_seconds
                return int(count), max(1, int(ttl))
            except Exception:
                self._mark_redis_unavailable()

        now = time.time()
        with self._lock:
            self._purge_expired(key)
            item = self._memory.get(key)
            if item is None:
                expires_at = now + window_seconds
                self._memory[key] = (1, expires_at)
                return 1, window_seconds
            new_count = int(item[0]) + 1
            expires_at = item[1] or (now + window_seconds)
            self._memory[key] = (new_count, expires_at)
            ttl_remaining = max(1, int(expires_at - now))
            return new_count, ttl_remaining


class RateLimiter:
    """Shared Redis-backed rate limiter."""

    def __init__(self, cache: CacheBackend) -> None:
        self.cache = cache

    def check(self, identifier: str, limit: int, window_seconds: int) -> Tuple[bool, int, int]:
        """Returns (allowed, remaining, retry_after_seconds)."""
        key = f"ratelimit:{identifier}"
        count, ttl = self.cache.incr_with_window(key, window_seconds)
        allowed = count <= limit
        remaining = max(0, limit - count)
        return allowed, remaining, ttl


class IdempotencyStore:
    """Stores idempotency results keyed by user + endpoint + Idempotency-Key."""

    def __init__(self, cache: CacheBackend, ttl_seconds: int = 86400) -> None:
        self.cache = cache
        self.ttl_seconds = ttl_seconds

    def get_record(self, scope: str, idempotency_key: str) -> Optional[Dict[str, Any]]:
        raw = self.cache.get(f"idemp:{scope}:{idempotency_key}")
        if raw is None:
            return None
        return json.loads(raw)

    def save_record(self, scope: str, idempotency_key: str, status_code: int, body: Dict[str, Any]) -> None:
        payload = json.dumps({"status_code": status_code, "body": body}, default=str)
        self.cache.set(f"idemp:{scope}:{idempotency_key}", payload, ttl_seconds=self.ttl_seconds)


class JobStore:
    """Tracks asynchronous job states across FastAPI and Celery workers."""

    def __init__(self, cache: CacheBackend, ttl_seconds: int = 86400 * 7) -> None:
        self.cache = cache
        self.ttl_seconds = ttl_seconds

    def save_job(self, job_id: str, data: Dict[str, Any]) -> None:
        self.cache.set(f"job:{job_id}", json.dumps(data, default=str), ttl_seconds=self.ttl_seconds)

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        raw = self.cache.get(f"job:{job_id}")
        return json.loads(raw) if raw else None

    def set_active_job(self, job_type: str, resource_id: str, job_id: str) -> None:
        self.cache.set(f"active_job:{job_type}:{resource_id}", job_id, ttl_seconds=self.ttl_seconds)

    def claim_active_job(self, job_type: str, resource_id: str, job_id: str) -> bool:
        """Atomically claim active_job:<type>:<resource_id> with NX semantics (no check-then-set race)."""
        key = f"active_job:{job_type}:{resource_id}"
        client = self.cache._get_redis()
        if client is not None:
            try:
                return bool(client.set(key, job_id, nx=True, ex=self.ttl_seconds))
            except Exception:
                self.cache._mark_redis_unavailable()
        with self.cache._lock:
            self.cache._purge_expired(key)
            if key in self.cache._memory:
                return False
            self.cache._memory[key] = (job_id, time.time() + self.ttl_seconds)
            return True

    def get_active_job(self, job_type: str, resource_id: str) -> Optional[str]:
        return self.cache.get(f"active_job:{job_type}:{resource_id}")

    def clear_active_job(self, job_type: str, resource_id: str, job_id: Optional[str] = None) -> bool:
        """Atomically clear active job reference (ownership-aware when job_id is supplied)."""
        key = f"active_job:{job_type}:{resource_id}"
        if job_id is None:
            self.cache.delete(key)
            return True
        return self.cache.release_lock(key, job_id)


_cache_backend = CacheBackend()
rate_limiter = RateLimiter(_cache_backend)
idempotency_store = IdempotencyStore(_cache_backend)
job_store = JobStore(_cache_backend)


def get_cache_backend() -> CacheBackend:
    return _cache_backend
