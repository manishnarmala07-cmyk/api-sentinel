import asyncio
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from redis.asyncio import Redis

from app.core.rate_limiting import RateLimiter
from app.core.response_cache import CachedResponse, ResponseCache


async def delete_rate_state(
    redis,
    limiter,
    policy_id,
    organization_id,
    api_key_id,
    service_id,
    algorithm,
    capacity,
    window_seconds,
    refill_rate,
):
    version = limiter._configuration_version(algorithm, capacity, window_seconds, refill_rate)
    await redis.delete(
        f"{limiter._key(policy_id, organization_id, api_key_id, service_id)}:{version}"
    )


async def wait_for_fixed_window_start(redis, window_seconds: int) -> None:
    seconds, microseconds = await redis.time()
    elapsed = (int(seconds) % window_seconds) + int(microseconds) / 1_000_000
    await asyncio.sleep(window_seconds - elapsed + 0.05)


@pytest.mark.asyncio
async def test_fixed_window_real_redis():
    redis = Redis.from_url("redis://localhost:6379/15", decode_responses=True)
    limiter = RateLimiter(redis)
    policy_id = uuid4()
    organization_id = uuid4()
    api_key_id = uuid4()
    service_id = uuid4()
    reset_policy = uuid4()
    reset_org = uuid4()
    reset_key = uuid4()
    reset_service = uuid4()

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
                3600,
                None,
            ))
        assert sum(decision.allowed for decision in decisions) == 10
        assert decisions[-1].remaining == 0
        assert decisions[-1].retry_after_seconds > 0
        await wait_for_fixed_window_start(redis, 1)
        first = await limiter.evaluate("fixed_window", reset_policy, reset_org, reset_key, reset_service, 1, 1, None)
        rejected = await limiter.evaluate("fixed_window", reset_policy, reset_org, reset_key, reset_service, 1, 1, None)
        assert first.allowed and not rejected.allowed
        await asyncio.sleep(1.1)
        assert (await limiter.evaluate(
            "fixed_window", reset_policy, reset_org, reset_key, reset_service, 1, 1, None
        )).allowed
    finally:
        async for key_name in redis.scan_iter(match=f"api-sentinel:rate:{policy_id}:*"):
            await redis.delete(key_name)
        async for key_name in redis.scan_iter(match=f"api-sentinel:rate:{reset_policy}:*"):
            await redis.delete(key_name)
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
            1,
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
            1,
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
            1,
            None,
        )
        assert not denied_again.allowed
        await asyncio.sleep(1.1)
        assert (await limiter.evaluate(
            "sliding_window",
            sliding_policy,
            sliding_org,
            sliding_key,
            sliding_service,
            2,
            1,
            None,
        )).allowed
    finally:
        await delete_rate_state(redis, limiter, sliding_policy, sliding_org, sliding_key, sliding_service, "sliding_window", 2, 1, None)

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
                1,
                3,
            )
            assert decision.allowed
        exhausted = await limiter.evaluate(
            "token_bucket",
            bucket_policy,
            bucket_org,
            bucket_key,
            bucket_service,
            3,
            1,
            3,
        )
        assert not exhausted.allowed
        await asyncio.sleep(0.4)
        assert (await limiter.evaluate(
            "token_bucket",
            bucket_policy,
            bucket_org,
            bucket_key,
            bucket_service,
            3,
            1,
            3,
        )).allowed
    finally:
        await delete_rate_state(redis, limiter, bucket_policy, bucket_org, bucket_key, bucket_service, "token_bucket", 3, 1, 3)
        await redis.aclose()


@pytest.mark.asyncio
async def test_cache_ttl_isolation_and_invalidation():
    redis = Redis.from_url("redis://localhost:6379/15", decode_responses=True)
    cache = ResponseCache(redis)
    organization = uuid4()
    service = uuid4()
    api_key_id = uuid4()
    try:
        namespace = await cache.namespace(organization, service)
        key = cache.key(
            organization,
            service,
            "GET",
            "/products",
            "category=tools",
            namespace,
            api_key_id,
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
        invalidated_key = cache.key(
            organization,
            service,
            "GET",
            "/products",
            "category=tools",
            invalidated_namespace,
        )
        assert await cache.get(invalidated_key) is None
        other_tenant_key = cache.key(
            uuid4(),
            service,
            "GET",
            "/products",
            "category=tools",
            namespace,
            api_key_id,
        )
        other_api_key_key = cache.key(
            organization,
            service,
            "GET",
            "/products",
            "category=tools",
            namespace,
            uuid4(),
        )
        assert other_tenant_key != key
        assert other_api_key_key != key
        duplicate_query_a = cache.key(
            organization,
            service,
            "GET",
            "/products",
            "tag=a&tag=b",
            namespace,
            api_key_id,
        )
        duplicate_query_b = cache.key(
            organization,
            service,
            "GET",
            "/products",
            "tag=b&tag=a",
            namespace,
            api_key_id,
        )
        different_accept = cache.key(
            organization,
            service,
            "GET",
            "/products",
            "category=tools",
            namespace,
            api_key_id,
            {"accept": "application/xml"},
        )
        assert duplicate_query_a != duplicate_query_b
        assert different_accept != key
        await redis.delete(key)
    finally:
        await redis.delete(cache.service_namespace_key(organization, service))
        await redis.aclose()


def test_authorized_service_cache_invalidation_and_config_change(client):
    from app.core.response_cache import ResponseCache
    from app.main import app

    auth_headers, organization, _, service, _ = _register_org_service(
        client,
        "cache-invalidation",
    )
    previous_redis, isolated_redis = _use_isolated_redis(app, client)
    cache = ResponseCache(isolated_redis)
    organization_id = UUID(organization["id"])
    service_id = UUID(service["id"])
    try:
        namespace = client.portal.call(cache.namespace, organization_id, service_id)
        denied = client.post(
            f"/api/v1/organizations/{organization['id']}/services/{service['id']}/cache/invalidate",
        )
        assert denied.status_code == 401

        invalidated = client.post(
            f"/api/v1/organizations/{organization['id']}/services/{service['id']}/cache/invalidate",
            headers=auth_headers,
        )
        assert invalidated.status_code == 204

        config_change = client.patch(
            f"/api/v1/organizations/{organization['id']}/services/{service['id']}",
            headers=auth_headers,
            json={"cache_ttl_seconds": 120},
        )
        assert config_change.status_code == 200

        next_namespace = client.portal.call(cache.namespace, organization_id, service_id)
        assert int(next_namespace) == int(namespace) + 2
    finally:
        client.portal.call(isolated_redis.delete, cache.service_namespace_key(organization_id, service_id))
        client.portal.call(isolated_redis.aclose)
        app.state.redis_client = previous_redis


def test_successful_gateway_write_invalidates_service_cache(client, test_engine):
    import httpx
    from app.core.response_cache import ResponseCache
    from app.main import app

    _, organization, api_key, service, instance = _register_org_service(
        client,
        "write-invalidation",
    )
    _set_instance_healthy(test_engine, instance["id"])
    previous_redis, isolated_redis = _use_isolated_redis(app, client)
    cache = ResponseCache(isolated_redis)
    organization_id = UUID(organization["id"])
    service_id = UUID(service["id"])
    namespace_key = cache.service_namespace_key(organization_id, service_id)
    client.portal.call(isolated_redis.set, namespace_key, "7")
    previous_http = getattr(app.state, "http_client", None)
    app.state.http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"updated": True}))
    )
    try:
        response = client.post(
            "/gateway/products/products",
            headers={"X-API-Key": api_key["full_key"]},
            json={"name": "Updated Product"},
        )
        assert response.status_code == 200
        assert client.portal.call(isolated_redis.get, namespace_key) == "8"
    finally:
        asyncio.run(app.state.http_client.aclose())
        app.state.http_client = previous_http
        client.portal.call(isolated_redis.delete, namespace_key)
        client.portal.call(isolated_redis.aclose)
        app.state.redis_client = previous_redis


@pytest.mark.asyncio
async def test_rate_limit_concurrency_tenant_identity_and_policy_change():
    redis = Redis.from_url("redis://localhost:6379/15", decode_responses=True)
    limiter = RateLimiter(redis)
    policy = uuid4()
    organization = uuid4()
    api_key = uuid4()
    service = uuid4()
    try:
        decisions = await asyncio.gather(*[
            limiter.evaluate("fixed_window", policy, organization, api_key, service, 17, 3600, None)
            for _ in range(50)
        ])
        assert sum(item.allowed for item in decisions) == 17
        assert all(item.remaining >= 0 for item in decisions)

        other_org_id = uuid4()
        other_api_key_id = uuid4()
        other_service_id = uuid4()
        other_org = await limiter.evaluate("fixed_window", policy, other_org_id, api_key, service, 17, 3600, None)
        other_api_key = await limiter.evaluate("fixed_window", policy, organization, other_api_key_id, service, 17, 3600, None)
        other_service = await limiter.evaluate("fixed_window", policy, organization, api_key, other_service_id, 17, 3600, None)
        assert other_org.allowed and other_api_key.allowed and other_service.allowed

        org_scope = uuid4()
        one_limit = await limiter.evaluate("fixed_window", policy, org_scope, api_key, None, 1, 60, None)
        one_reject = await limiter.evaluate("fixed_window", policy, org_scope, api_key, None, 1, 60, None)
        assert one_limit.allowed and not one_reject.allowed

        await limiter.evaluate("fixed_window", policy, organization, api_key, service, 1, 60, None)
        changed_policy_config = await limiter.evaluate(
            "fixed_window", policy, organization, api_key, service, 2, 60, None
        )
        assert changed_policy_config.allowed
    finally:
        async for key_name in redis.scan_iter(match=f"api-sentinel:rate:{policy}:*"):
            await redis.delete(key_name)
        await redis.aclose()


def _register_org_service(client, suffix: str, *, cache_enabled: bool = True, capacity: int = 100):
    email = f"{suffix}@example.com"
    password = "StrongPassword123!"
    assert client.post(
        "/api/v1/auth/register",
        json={"full_name": suffix, "email": email, "password": password},
    ).status_code == 201
    token = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    ).json()["access_token"]
    auth_headers = {"Authorization": f"Bearer {token}"}
    organization = client.post(
        "/api/v1/organizations",
        headers=auth_headers,
        json={"name": suffix, "slug": f"{suffix}-{uuid4().hex[:8]}"},
    ).json()
    api_key = client.post(
        f"/api/v1/organizations/{organization['id']}/api-keys",
        headers=auth_headers,
        json={"name": "Part 4 key"},
    ).json()
    service = client.post(
        f"/api/v1/organizations/{organization['id']}/services",
        headers=auth_headers,
        json={
            "name": "Products",
            "slug": "products",
            "cache_enabled": cache_enabled,
            "cache_ttl_seconds": 60,
        },
    ).json()
    client.post(
        f"/api/v1/organizations/{organization['id']}/rate-limit-policies",
        headers=auth_headers,
        json={
            "name": "Gateway test limit",
            "algorithm": "fixed_window",
            "capacity": capacity,
            "time_window_seconds": 60,
            "service_id": service["id"],
        },
    )
    instance = client.post(
        f"/api/v1/organizations/{organization['id']}/services/{service['id']}/instances",
        headers=auth_headers,
        json={"instance_name": "test-backend", "base_url": "http://127.0.0.1:8001"},
    ).json()
    return auth_headers, organization, api_key, service, instance


def _set_instance_healthy(test_engine, instance_id: str):
    async def update():
        from sqlalchemy import update
        from uuid import UUID
        async with test_engine.begin() as connection:
            await connection.execute(
                update(ServiceInstance)
                .where(ServiceInstance.id == UUID(instance_id))
                .values(health_status=HealthStatus.HEALTHY)
            )

    from app.models.entities import HealthStatus, ServiceInstance
    asyncio.run(update())


def _use_isolated_redis(app, client):
    redis = Redis.from_url("redis://localhost:6379/15", decode_responses=True)
    previous = getattr(app.state, "redis_client", None)
    app.state.redis_client = redis
    client.portal.call(redis.ping)
    return previous, redis


def test_gateway_rate_limit_precedes_cache_and_never_forwards_rejected_request(
    client, test_engine, monkeypatch
):
    import httpx
    from app.main import app

    auth_headers, organization, api_key, service, instance = _register_org_service(client, "rate-cache", capacity=2)
    organization_policy = client.post(
        f"/api/v1/organizations/{organization['id']}/rate-limit-policies",
        headers=auth_headers,
        json={
            "name": "Organization fallback",
            "algorithm": "fixed_window",
            "capacity": 1,
            "time_window_seconds": 60,
        },
    )
    assert organization_policy.status_code == 201
    _set_instance_healthy(test_engine, instance["id"])
    previous_redis, isolated_redis = _use_isolated_redis(app, client)
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"calls": calls})

    previous_http = getattr(app.state, "http_client", None)
    app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        headers = {"X-API-Key": api_key["full_key"], "X-Correlation-ID": "first-request"}
        first = client.get("/gateway/products/products?x=1", headers=headers)
        second = client.get("/gateway/products/products?x=1", headers=headers)
        third = client.get("/gateway/products/products?x=1", headers=headers)
        assert (first.status_code, first.headers["X-Cache"]) == (200, "MISS")
        assert (second.status_code, second.headers["X-Cache"]) == (200, "HIT")
        assert third.status_code == 429
        assert third.headers["Retry-After"]
        assert third.headers["X-RateLimit-Remaining"] == "0"
        assert calls == 1
        assert second.headers["X-Correlation-ID"] == "first-request"
        assert first.headers["X-Correlation-ID"] == "first-request"
    finally:
        asyncio.run(app.state.http_client.aclose())
        app.state.http_client = previous_http
        client.portal.call(isolated_redis.aclose)
        app.state.redis_client = previous_redis


@pytest.mark.parametrize(
    "upstream_status,upstream_headers,request_headers,cache_enabled,method",
    [
        (200, {"Set-Cookie": "session=secret"}, {}, True, "GET"),
        (200, {"Cache-Control": "private"}, {}, True, "GET"),
        (200, {"Cache-Control": "no-store"}, {}, True, "GET"),
        (200, {"Cache-Control": "no-cache"}, {}, True, "GET"),
        (200, {"Vary": "Accept"}, {}, True, "GET"),
        (200, {}, {"Cache-Control": "no-store"}, True, "GET"),
        (200, {}, {"Cache-Control": "no-cache"}, True, "GET"),
        (200, {}, {"Cookie": "session=secret"}, True, "GET"),
        (200, {}, {"Authorization": "Bearer user-token"}, True, "GET"),
        (500, {}, {}, True, "GET"),
        (200, {}, {}, False, "GET"),
        (200, {}, {}, True, "POST"),
    ],
)
def test_non_cacheable_gateway_responses_bypass_cache(
    client, test_engine, upstream_status, upstream_headers, request_headers, cache_enabled, method, monkeypatch
):
    import httpx
    from app.core.config import get_settings
    from app.main import app

    monkeypatch.setattr(
        "app.api.routes.gateway.get_settings",
        lambda: get_settings().model_copy(
            update={"circuit_breaker_enabled": False, "gateway_max_attempts": 1}
        ),
    )
    _, _, api_key, _, instance = _register_org_service(
        client,
        f"nocache{uuid4().hex[:8]}",
        cache_enabled=cache_enabled,
    )
    _set_instance_healthy(test_engine, instance["id"])
    previous_redis, isolated_redis = _use_isolated_redis(app, client)
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(upstream_status, headers=upstream_headers, content=b"payload")

    previous_http = getattr(app.state, "http_client", None)
    app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        headers = {"X-API-Key": api_key["full_key"], **request_headers}
        first = client.request(method, "/gateway/products/products", headers=headers)
        second = client.request(method, "/gateway/products/products", headers=headers)
        assert first.status_code == upstream_status
        assert second.status_code == upstream_status
        assert first.headers["X-Cache"] == "BYPASS"
        assert second.headers["X-Cache"] == "BYPASS"
        assert calls == 2
    finally:
        asyncio.run(app.state.http_client.aclose())
        app.state.http_client = previous_http
        client.portal.call(isolated_redis.aclose)
        app.state.redis_client = previous_redis


def test_oversized_backend_response_bypasses_cache(client, test_engine):
    import httpx
    from app.main import app

    _, _, api_key, _, instance = _register_org_service(
        client,
        f"oversize{uuid4().hex[:8]}",
    )
    _set_instance_healthy(test_engine, instance["id"])
    previous_redis, isolated_redis = _use_isolated_redis(app, client)
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"x" * 1_048_577)

    previous_http = getattr(app.state, "http_client", None)
    app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        headers = {"X-API-Key": api_key["full_key"]}
        first = client.get("/gateway/products/products", headers=headers)
        second = client.get("/gateway/products/products", headers=headers)
        assert first.status_code == 200
        assert second.status_code == 200
        assert first.headers["X-Cache"] == "BYPASS"
        assert second.headers["X-Cache"] == "BYPASS"
        assert calls == 2
    finally:
        asyncio.run(app.state.http_client.aclose())
        app.state.http_client = previous_http
        client.portal.call(isolated_redis.aclose)
        app.state.redis_client = previous_redis


def test_gateway_fails_closed_when_rate_limit_redis_fails(client, test_engine, monkeypatch):
    import httpx
    from app.core.rate_limiting import RateLimiter
    from app.main import app

    _, _, api_key, _, instance = _register_org_service(client, "redis-failure")
    _set_instance_healthy(test_engine, instance["id"])
    previous_redis, isolated_redis = _use_isolated_redis(app, client)
    upstream_calls = 0

    async def failed_evaluate(*args, **kwargs):
        raise ConnectionError("private redis error")

    monkeypatch.setattr(RateLimiter, "evaluate", failed_evaluate)

    def handler(request):
        nonlocal upstream_calls
        upstream_calls += 1
        return httpx.Response(200, json={"ok": True})

    previous_http = getattr(app.state, "http_client", None)
    app.state.http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        response = client.get(
            "/gateway/products/products",
            headers={"X-API-Key": api_key["full_key"]},
        )
        assert response.status_code == 503
        assert response.json()["detail"] == "Rate limiting infrastructure unavailable"
        assert upstream_calls == 0
    finally:
        asyncio.run(app.state.http_client.aclose())
        app.state.http_client = previous_http
        client.portal.call(isolated_redis.aclose)
        app.state.redis_client = previous_redis


def test_gateway_can_be_configured_fail_open_when_rate_limiter_fails(
    client, test_engine, monkeypatch
):
    import httpx
    from app.core.config import get_settings
    from app.core.rate_limiting import RateLimiter
    from app.main import app

    _, _, api_key, _, instance = _register_org_service(
        client,
        "redis-fail-open",
        cache_enabled=False,
    )
    _set_instance_healthy(test_engine, instance["id"])
    previous_redis, isolated_redis = _use_isolated_redis(app, client)
    monkeypatch.setattr(
        "app.api.routes.gateway.get_settings",
        lambda: get_settings().model_copy(
            update={
                "redis_rate_limit_failure_strategy": "fail_open",
                "circuit_breaker_enabled": False,
            }
        ),
    )

    async def failed_evaluate(*args, **kwargs):
        raise ConnectionError("private redis error")

    monkeypatch.setattr(RateLimiter, "evaluate", failed_evaluate)
    previous_http = getattr(app.state, "http_client", None)
    app.state.http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"ok": True})
        )
    )
    try:
        response = client.get(
            "/gateway/products/products",
            headers={"X-API-Key": api_key["full_key"]},
        )
        assert response.status_code == 200
        assert response.headers["X-RateLimit-Status"] == "unavailable"
    finally:
        asyncio.run(app.state.http_client.aclose())
        app.state.http_client = previous_http
        client.portal.call(isolated_redis.aclose)
        app.state.redis_client = previous_redis
