"""Reusable integration test helpers and fixtures for real Redis and Celery multi-worker tests.

All helpers enforce isolation (dedicated Redis DB/namespace, unique Celery queues, explicit cleanup)
and explicit skipping when required external infrastructure is unavailable.
"""

from contextlib import contextmanager
import os
import subprocess
import sys
import time
from typing import Iterator, List, Optional
import uuid
import pytest
import redis

from app.core.cache import CacheBackend, JobStore
from app.core.config import get_settings


def get_test_redis_url() -> str:
    """Return an isolated Redis URL (defaults to DB 15 on the configured Redis host)."""
    env_url = os.getenv("TEST_REDIS_URL")
    if env_url:
        return env_url
    base = get_settings().redis_url.rsplit("/", 1)[0]
    return f"{base}/15"


def get_test_celery_broker_url() -> str:
    """Return an isolated Celery broker URL (defaults to Redis DB 14)."""
    env_url = os.getenv("TEST_CELERY_BROKER_URL")
    if env_url:
        return env_url
    base = get_settings().redis_url.rsplit("/", 1)[0]
    return f"{base}/14"


def check_redis_available(url: str, *, timeout_seconds: float = 0.5) -> bool:
    """Return True if a live Redis server responds to PING at url."""
    client: Optional[redis.Redis] = None
    try:
        client = redis.Redis.from_url(
            url,
            socket_connect_timeout=timeout_seconds,
            socket_timeout=timeout_seconds,
            decode_responses=True,
        )
        return bool(client.ping())
    except Exception:
        return False
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def require_live_redis(url: Optional[str] = None) -> str:
    """Return the live Redis URL or explicitly skip the test with a clear reason."""
    target = url or get_test_redis_url()
    if not check_redis_available(target):
        pytest.skip(
            f"Real Redis server is not reachable at {target}; "
            "real Redis/Celery distributed guarantee is NOT verified in this run."
        )
    return target


@contextmanager
def isolated_redis_namespace(url: Optional[str] = None) -> Iterator[tuple[CacheBackend, JobStore, str]]:
    """
    Provide a live CacheBackend + JobStore paired with a unique key prefix, deleting only
    keys created under that prefix on exit (never calls FLUSHALL or touches production keys).
    """
    target_url = require_live_redis(url)
    prefix = f"testpilot_it_{uuid.uuid4().hex[:10]}"
    cache = CacheBackend(redis_url=target_url)
    store = JobStore(cache)
    raw = redis.Redis.from_url(target_url, decode_responses=True)
    try:
        yield cache, store, prefix
    finally:
        try:
            keys: List[str] = list(raw.scan_iter(match=f"*{prefix}*"))
            if keys:
                raw.delete(*keys)
        except Exception:
            pass
        try:
            raw.close()
        except Exception:
            pass


def start_celery_worker_subprocess(
    *,
    broker_url: str,
    result_backend: str,
    queue_name: str,
    hostname: str,
    startup_timeout_seconds: float = 15.0,
) -> subprocess.Popen:
    """
    Spawn an isolated single-process Celery worker listening ONLY on queue_name.

    Uses --pool=solo for reliable Windows/Linux cross-platform execution without prefork issues.
    """
    env = dict(os.environ)
    env["CELERY_BROKER_URL"] = broker_url
    env["CELERY_RESULT_BACKEND"] = result_backend
    env["CELERY_TASK_ALWAYS_EAGER"] = "false"
    env["REDIS_URL"] = get_test_redis_url()

    cmd = [
        sys.executable,
        "-m",
        "celery",
        "-A",
        "app.workers.celery_app:celery_app",
        "worker",
        "--pool=solo",
        "--loglevel=warning",
        "-Q",
        queue_name,
        "-n",
        hostname,
    ]
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + startup_timeout_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            _, err = proc.communicate(timeout=5)
            raise RuntimeError(f"Celery worker '{hostname}' exited prematurely: {err[:500]}")
        time.sleep(0.2)
        if time.monotonic() >= (deadline - startup_timeout_seconds + 2.0):
            return proc
    return proc


def stop_celery_worker_subprocess(proc: subprocess.Popen, *, grace_seconds: float = 5.0) -> None:
    """Gracefully terminate a spawned Celery worker subprocess with bounded fallback kill."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5.0)
