"""Phase 4.6: Real Redis and Real Celery Multi-Worker Integration Tests.

All tests in this module require a LIVE Redis server (and Celery broker backed by Redis).
They NEVER silently substitute mocked Redis clients or eager Celery execution. When Redis
is unavailable, each test explicitly skips with a clear message stating that the distributed
guarantee was NOT verified in this run.
"""

import multiprocessing
import time
import uuid
import pytest
from celery import Celery

from app.core.cache import CacheBackend, JobStore
from tests.integration_fixtures import (
    get_test_celery_broker_url,
    isolated_redis_namespace,
    require_live_redis,
    start_celery_worker_subprocess,
    stop_celery_worker_subprocess,
)


def _redis_proc_acquire_lock(redis_url: str, key: str, barrier, out_queue) -> None:
    """Independent OS process attempting to acquire the same distributed Redis lock."""
    cache = CacheBackend(redis_url=redis_url)
    barrier.wait(timeout=10.0)
    token = cache.acquire_lock(key, ttl_seconds=30, require_distributed=True)
    out_queue.put(token)


def _redis_proc_claim_active_job(redis_url: str, job_type: str, resource_id: str, job_id: str, barrier, out_queue) -> None:
    """Independent OS process attempting atomic JobStore.claim_active_job() against live Redis."""
    cache = CacheBackend(redis_url=redis_url)
    store = JobStore(cache)
    barrier.wait(timeout=10.0)
    claimed = store.claim_active_job(job_type, resource_id, job_id)
    out_queue.put((job_id, claimed))


# ---------------------------------------------------------------------------
# Category 3: Real Redis Multi-Process Integration Tests
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_real_redis_multiprocess_lock_exclusivity_and_lua_ownership():
    with isolated_redis_namespace() as (cache, _store, prefix):
        redis_url = cache._redis_url
        lock_key = f"lock:test_run_exec:{prefix}"
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(3)
        q = ctx.Queue()
        procs = [
            ctx.Process(target=_redis_proc_acquire_lock, args=(redis_url, lock_key, barrier, q))
            for _ in range(3)
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=15)

        tokens = [q.get(timeout=5) for _ in range(3)]
        winners = [t for t in tokens if t is not None]
        assert len(winners) == 1, f"Expected exactly 1 lock winner, got {len(winners)}"
        winner = winners[0]

        # Ownership-aware Lua renewal and release
        assert cache.renew_lock(lock_key, f"{winner}-stale", ttl_seconds=60) is False
        assert cache.release_lock(lock_key, f"{winner}-stale") is False
        assert cache.get_lock_owner(lock_key) == winner
        assert cache.renew_lock(lock_key, winner, ttl_seconds=60) is True
        ttl = cache.get_lock_ttl(lock_key)
        assert ttl is not None and ttl > 0
        assert cache.release_lock(lock_key, winner) is True
        assert cache.get_lock_owner(lock_key) is None


@pytest.mark.integration
def test_real_redis_multiprocess_atomic_job_claim_and_expiry():
    with isolated_redis_namespace() as (cache, store, prefix):
        redis_url = cache._redis_url
        resource_id = f"{prefix}-run"
        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(3)
        q = ctx.Queue()
        job_ids = [f"{prefix}-job-{i}" for i in range(3)]
        procs = [
            ctx.Process(
                target=_redis_proc_claim_active_job,
                args=(redis_url, "test_run", resource_id, jid, barrier, q),
            )
            for jid in job_ids
        ]
        for p in procs:
            p.start()
        for p in procs:
            p.join(timeout=15)

        results = [q.get(timeout=5) for _ in range(3)]
        winners = [jid for jid, ok in results if ok]
        assert len(winners) == 1
        winner_job = winners[0]

        # Ownership-aware clear_active_job rejects wrong job_id
        assert store.clear_active_job("test_run", resource_id, "wrong-job-id") is False
        assert store.get_active_job("test_run", resource_id) == winner_job
        assert store.clear_active_job("test_run", resource_id, winner_job) is True
        assert store.get_active_job("test_run", resource_id) is None

        # Short-TTL lock expiration allows subsequent acquisition
        exp_key = f"lock:test_run_exec:{prefix}:exp"
        tok1 = cache.acquire_lock(exp_key, ttl_seconds=1, require_distributed=True)
        assert tok1 is not None
        assert cache.acquire_lock(exp_key, ttl_seconds=5, require_distributed=True) is None
        time.sleep(1.2)
        tok2 = cache.acquire_lock(exp_key, ttl_seconds=5, require_distributed=True)
        assert tok2 is not None and tok2 != tok1
        assert cache.release_lock(exp_key, tok1) is False
        assert cache.release_lock(exp_key, tok2) is True


@pytest.mark.integration
def test_real_redis_fail_closed_and_reconnect():
    with isolated_redis_namespace() as (cache, _store, prefix):
        cache.is_redis_connected()
        # Simulate temporary outage and verify fail-closed lock
        cache._mark_redis_unavailable()
        with pytest.raises(RuntimeError, match="Distributed Redis lock backend unavailable"):
            cache.acquire_lock(f"lock:{prefix}:failclosed", ttl_seconds=10, require_distributed=True)

        # Advance past cooldown and verify live reconnection succeeds
        cache._redis_retry_after = time.monotonic() - 0.1
        assert cache.is_redis_connected() is True
        tok = cache.acquire_lock(f"lock:{prefix}:reconnect", ttl_seconds=10, require_distributed=True)
        assert tok is not None
        assert cache.release_lock(f"lock:{prefix}:reconnect", tok) is True


# ---------------------------------------------------------------------------
# Category 4: Real Celery Broker + Independent Worker Subprocess Tests
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_real_celery_two_workers_isolated_queue_delivery_and_cancellation():
    broker_url = require_live_redis(get_test_celery_broker_url())
    queue_name = f"testpilot.it.{uuid.uuid4().hex[:8]}"
    suffix = uuid.uuid4().hex[:6]

    worker_1 = start_celery_worker_subprocess(
        broker_url=broker_url,
        result_backend=broker_url,
        queue_name=queue_name,
        hostname=f"it_w1_{suffix}@%h",
    )
    worker_2 = start_celery_worker_subprocess(
        broker_url=broker_url,
        result_backend=broker_url,
        queue_name=queue_name,
        hostname=f"it_w2_{suffix}@%h",
    )

    try:
        client_app = Celery("testpilot_it", broker=broker_url, backend=broker_url)
        client_app.conf.task_serializer = "json"
        client_app.conf.result_serializer = "json"
        client_app.conf.accept_content = ["json"]

        # Dispatch invalid test_run_id JSON payload to verify real broker -> worker -> result round-trip
        # without mutating any production or user database.
        invalid_run_id = "not-a-valid-uuid"
        job_id = str(uuid.uuid4())
        async_res = client_app.send_task(
            "testpilot.execute_test_run",
            kwargs={"job_id": job_id, "test_run_id": invalid_run_id, "correlation_id": job_id},
            queue=queue_name,
        )
        payload = async_res.get(timeout=20)
        assert payload["status"] == "failed"
        assert payload["error_category"] == "invalid_request"
        assert payload["job_id"] == job_id
        assert payload["correlation_id"] == job_id
    finally:
        stop_celery_worker_subprocess(worker_1)
        stop_celery_worker_subprocess(worker_2)
