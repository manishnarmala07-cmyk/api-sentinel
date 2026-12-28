import asyncio
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from app.core.rate_limiting import RateLimiter
from app.core.response_cache import CachedResponse, ResponseCache


@pytest.mark.asyncio
async def test_fixed_window_real_redis():
    redis = Redis.from_url("redis://localhost:6379/15", decode_responses=True)
    key_prefix = f"test:{uuid4()}"
    limiter = RateLimiter(redis)
    policy_id = uuid4()
    organization_id = uuid4()
    api_key_id = uuid4()
    service_id = uuid4()

    try:
        decisions = []
        for _ in range(12):
            decisions.append(await limiter.evaluate(
                "fixed_window",
                policy_id,
                organization_id,
                api_key_id,
                service_id,
                10,
                60,
                None,
            ))
        assert sum(decision.allowed for decision in decisions) == 10
        assert decisions[-1].remaining == 0
        assert decisions[-1].retry_after_seconds > 0
    finally:
        await redis.delete(
            f"api-sentinel:rate:{policy_id}:{organization_id}:{api_key_id}:{service_id}"
        )
        await redis.aclose()


@pytest.mark.asyncio
async def test_sliding_and_token_bucket_real_redis():
    redis = Redis.from_url("redis://localhost:6379/15", decode_responses=True)
    limiter = RateLimiter(redis)

    sliding_policy = uuid4()
    sliding_org = uuid4()
    sliding_key = uuid4()
    sliding_service = uuid4()
    try:
        allowed = await limiter.evaluate(
            "sliding_window",
            sliding_policy,
            sliding_org,
            sliding_key,
            sliding_service,
            2,
            2,
            None,
        )
        assert allowed.allowed
        denied = await limiter.evaluate(
            "sliding_window",
            sliding_policy,
            sliding_org,
            sliding_key,
            sliding_service,
            2,
            2,
            None,
        )
        assert denied.allowed
        denied_again = await limiter.evaluate(
            "sliding_window",
            sliding_policy,
            sliding_org,
            sliding_key,
            sliding_service,
            2,
            2,
            None,
        )
        assert not denied_again.allowed
    finally:
        await redis.delete(
            f"api-sentinel:rate:{sliding_policy}:{sliding_org}:{sliding_key}:{sliding_service}"
        )

    bucket_policy = uuid4()
    bucket_org = uuid4()
    bucket_key = uuid4()
    bucket_service = uuid4()
    try:
        for _ in range(3):
            decision = await limiter.evaluate(
                "token_bucket",
                bucket_policy,
                bucket_org,
                bucket_key,
                bucket_service,
                3,
                60,
                60,
            )
            assert decision.allowed
        exhausted = await limiter.evaluate(
            "token_bucket",
            bucket_policy,
            bucket_org,
            bucket_key,
            bucket_service,
            3,
            60,
            60,
        )
        assert not exhausted.allowed
    finally:
        await redis.delete(
            f"api-sentinel:rate:{bucket_policy}:{bucket_org}:{bucket_key}:{bucket_service}"
        )
        await redis.aclose()


@pytest.mark.asyncio
async def test_cache_ttl_isolation_and_invalidation():
    redis = Redis.from_url("redis://localhost:6379/15", decode_responses=True)
    cache = ResponseCache(redis)
    organization = uuid4()
    service = uuid4()
    try:
        namespace = await cache.namespace(organization, service)
        key = cache.key(
            organization,
            service,
            "GET",
            "/products",
            "category=tools",
            namespace,
            uuid4(),
        )
        await cache.set(
            key,
            CachedResponse(
                status_code=200,
                body=b'{"products":[]}',
                headers={"content-type": "application/json"},
                created_at=1.0,
            ),
            1,
        )
        cached = await cache.get(key)
        assert cached is not None
        await asyncio.sleep(1.2)
        assert await cache.get(key) is None

        await cache.set(
            key,
            CachedResponse(
                status_code=200,
                body=b"test",
                headers={"content-type": "text/plain"},
                created_at=1.0,
            ),
            60,
        )
        await cache.invalidate_service(organization, service)
        invalidated_namespace = await cache.namespace(organization, service)
        assert invalidated_namespace != namespace
    finally:
        await redis.delete(cache.service_namespace_key(organization, service))
        await redis.aclose()
