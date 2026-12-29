import asyncio
from datetime import datetime, timezone
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.circuit_breaker import CircuitBreaker
from app.core.config import get_settings
from app.core.request_events import (
    REQUEST_EVENT_CONSUMER_GROUP,
    REQUEST_EVENT_DEAD_LETTER_STREAM,
    REQUEST_EVENT_STREAM,
    RequestEvent,
    build_request_event,
    ensure_request_event_consumer_group,
    publish_request_event,
    request_event_queue_stats,
)
from app.core.gateway_resilience import forward_with_retries
from app.core.retry_policy import retry_delay_seconds
from app.models.entities import HealthStatus, RequestEventRecord, ServiceInstance
from app.workers import request_event_worker as worker_module
from app.workers.request_event_worker import RequestEventWorker


def _settings(**updates):
    defaults = {
        "circuit_breaker_enabled": False,
        "circuit_breaker_failure_threshold": 3,
        "circuit_breaker_recovery_seconds": 30,
        "circuit_breaker_half_open_max_probes": 1,
        "gateway_max_attempts": 3,
        "gateway_retry_base_delay_seconds": 0,
        "gateway_retry_max_delay_seconds": 0,
        "gateway_retry_jitter_seconds": 0,
        "gateway_retry_time_budget_seconds": 2,
        "gateway_connect_timeout_seconds": 1,
        "gateway_read_timeout_seconds": 1,
        "request_event_batch_size": 10,
        "request_event_block_ms": 1,
        "request_event_claim_idle_ms": 1,
        "request_event_max_attempts": 3,
        "request_event_stream_maxlen": 1000,
        "request_event_dead_letter_maxlen": 1000,
    }
    defaults.update(updates)
    return get_settings().model_copy(update=defaults)


def _event(event_id: UUID | None = None, **updates) -> RequestEvent:
    values = {
        "event_id": event_id or uuid4(),
        "request_id": f"request-{uuid4()}",
        "timestamp": datetime.now(timezone.utc),
        "tenant_id": uuid4(),
        "service_id": uuid4(),
        "endpoint": "/gateway/{service_slug}/{path:path}",
        "method": "GET",
        "status_code": 200,
        "latency_ms": 12,
        "upstream_latency_ms": 8,
        "cache_hit": False,
        "rate_limited": False,
        "instance_id": uuid4(),
        "retry_count": 0,
        "error_category": None,
    }
    values.update(updates)
    return RequestEvent(**values)


def _redis() -> Redis:
    return Redis.from_url("redis://localhost:6379/15", decode_responses=True)


@pytest.mark.asyncio
async def test_circuit_breaker_closed_open_half_open_and_recovery():
    redis = _redis()
    instance_id = uuid4()
    other_instance_id = uuid4()
    breaker = CircuitBreaker(
        redis,
        enabled=True,
        failure_threshold=2,
        recovery_seconds=1,
        half_open_max_probes=1,
        probe_lease_seconds=10,
    )
    key = breaker.key(instance_id)
    try:
        first = await breaker.acquire(instance_id)
        assert first.allowed and first.state == "closed"
        await breaker.record_failure(instance_id, first)

        second = await breaker.acquire(instance_id)
        assert second.allowed and second.state == "closed"
        assert await breaker.record_failure(instance_id, second) == "open"
        assert not (await breaker.acquire(instance_id)).allowed
        other_instance = await breaker.acquire(other_instance_id)
        assert other_instance.allowed and other_instance.state == "closed"

        await asyncio.sleep(1.05)
        probe = await breaker.acquire(instance_id)
        assert probe.allowed and probe.state == "half_open"
        assert not (await breaker.acquire(instance_id)).allowed
        assert await breaker.record_success(instance_id, probe) == "closed"

        third = await breaker.acquire(instance_id)
        await breaker.record_failure(instance_id, third)
        fourth = await breaker.acquire(instance_id)
        assert await breaker.record_failure(instance_id, fourth) == "open"
        await asyncio.sleep(1.05)
        failed_probe = await breaker.acquire(instance_id)
        assert failed_probe.allowed and failed_probe.state == "half_open"
        assert await breaker.record_failure(instance_id, failed_probe) == "open"
        assert await redis.hget(key, "state") == "open"
    finally:
        await redis.delete(
            key,
            breaker.probes_key(instance_id),
            breaker.key(other_instance_id),
            breaker.probes_key(other_instance_id),
        )
        await redis.aclose()


@pytest.mark.asyncio
async def test_half_open_probe_limit_is_atomic_in_real_redis():
    redis = _redis()
    instance_id = uuid4()
    breaker = CircuitBreaker(
        redis,
        enabled=True,
        failure_threshold=1,
        recovery_seconds=0.02,
        half_open_max_probes=2,
        probe_lease_seconds=10,
    )
    key = breaker.key(instance_id)
    try:
        permit = await breaker.acquire(instance_id)
        await breaker.record_failure(instance_id, permit)
        await asyncio.sleep(0.04)
        permits = await asyncio.gather(*[
            breaker.acquire(instance_id)
            for _ in range(20)
        ])
        assert sum(permit.allowed for permit in permits) == 2
        assert all(permit.state == "half_open" for permit in permits)
    finally:
        await redis.delete(key, breaker.probes_key(instance_id))
        await redis.aclose()


@pytest.mark.asyncio
async def test_stale_half_open_probe_result_cannot_reopen_closed_circuit():
    redis = _redis()
    instance_id = uuid4()
    breaker = CircuitBreaker(
        redis,
        enabled=True,
        failure_threshold=1,
        recovery_seconds=0.02,
        half_open_max_probes=2,
        probe_lease_seconds=10,
    )
    key = breaker.key(instance_id)
    try:
        initial = await breaker.acquire(instance_id)
        await breaker.record_failure(instance_id, initial)
        await asyncio.sleep(0.04)
        probes = await asyncio.gather(
            breaker.acquire(instance_id),
            breaker.acquire(instance_id),
        )
        assert all(permit.allowed for permit in probes)
        await breaker.record_success(instance_id, probes[0])
        assert await breaker.record_failure(instance_id, probes[1]) == "closed"
        assert await redis.hget(key, "state") == "closed"
    finally:
        await redis.delete(key, breaker.probes_key(instance_id))
        await redis.aclose()


@pytest.mark.asyncio
async def test_abandoned_half_open_probe_lease_expires():
    redis = _redis()
    instance_id = uuid4()
    breaker = CircuitBreaker(
        redis,
        enabled=True,
        failure_threshold=1,
        recovery_seconds=0.01,
        half_open_max_probes=1,
        probe_lease_seconds=0.03,
    )
    try:
        permit = await breaker.acquire(instance_id)
        await breaker.record_failure(instance_id, permit)
        await asyncio.sleep(0.02)
        abandoned = await breaker.acquire(instance_id)
        assert abandoned.allowed and abandoned.state == "half_open"
        await asyncio.sleep(0.04)
        recovered = await breaker.acquire(instance_id)
        assert recovered.allowed and recovered.state == "half_open"
        await breaker.record_success(instance_id, recovered)
    finally:
        await redis.delete(
            breaker.key(instance_id),
            breaker.probes_key(instance_id),
        )
        await redis.aclose()


def _instances(count: int) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(id=uuid4(), base_url=f"http://backend-{index}.example")
        for index in range(count)
    ]


async def _url_for_instance(instance) -> str:
    return f"{instance.base_url}/resource"


@pytest.mark.asyncio
async def test_safe_request_retries_on_a_different_instance():
    instances = _instances(2)
    calls = []

    def handler(request):
        calls.append(request.url.host)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        outcome = await forward_with_retries(
            method="GET",
            url_for_instance=_url_for_instance,
            headers={},
            body=b"",
            instances=instances,
            client=client,
            redis=None,
            organization_id=uuid4(),
            service_id=uuid4(),
            settings=_settings(),
        )
        assert outcome.status_code == 200
        assert outcome.retry_count == 1
        assert calls == ["backend-0.example", "backend-1.example"]
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    "method,headers,expected_calls",
    [
        ("POST", {}, 1),
        ("PATCH", {"idempotency-key": "operation-123"}, 2),
    ],
)
@pytest.mark.asyncio
async def test_unsafe_requests_retry_only_with_idempotency_key(method, headers, expected_calls):
    instances = _instances(2)
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(503 if calls == 1 else 200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        outcome = await forward_with_retries(
            method=method,
            url_for_instance=_url_for_instance,
            headers=headers,
            body=b'{"value":1}',
            instances=instances,
            client=client,
            redis=None,
            organization_id=uuid4(),
            service_id=uuid4(),
            settings=_settings(),
        )
        assert calls == expected_calls
        assert outcome.retry_count == expected_calls - 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_timeout_retries_and_time_budget_bounds_backoff():
    instances = _instances(2)
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("simulated timeout")
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        outcome = await forward_with_retries(
            method="GET",
            url_for_instance=_url_for_instance,
            headers={},
            body=b"",
            instances=instances,
            client=client,
            redis=None,
            organization_id=uuid4(),
            service_id=uuid4(),
            settings=_settings(),
        )
        assert outcome.status_code == 200
        assert outcome.retry_count == 1
    finally:
        await client.aclose()

    calls = 0

    def slow_retry_handler(request):
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("simulated timeout")

    client = httpx.AsyncClient(transport=httpx.MockTransport(slow_retry_handler))
    try:
        outcome = await forward_with_retries(
            method="GET",
            url_for_instance=_url_for_instance,
            headers={},
            body=b"",
            instances=instances,
            client=client,
            redis=None,
            organization_id=uuid4(),
            service_id=uuid4(),
            settings=_settings(
                gateway_retry_time_budget_seconds=0.001,
                gateway_retry_base_delay_seconds=0.1,
                gateway_retry_max_delay_seconds=0.1,
            ),
        )
        assert outcome.status_code == 504
        assert outcome.retry_count == 0
        assert calls == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_non_retryable_connection_failure_returns_clear_502():
    def handler(request):
        raise httpx.ConnectError("simulated connection failure")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        outcome = await forward_with_retries(
            method="POST",
            url_for_instance=_url_for_instance,
            headers={},
            body=b"mutation",
            instances=_instances(1),
            client=client,
            redis=None,
            organization_id=uuid4(),
            service_id=uuid4(),
            settings=_settings(),
        )
        assert outcome.status_code == 502
        assert outcome.detail == "Could not connect to backend"
    finally:
        await client.aclose()

    empty_client = httpx.AsyncClient()
    try:
        no_instances = await forward_with_retries(
            method="GET",
            url_for_instance=_url_for_instance,
            headers={},
            body=b"",
            instances=[],
            client=empty_client,
            redis=None,
            organization_id=uuid4(),
            service_id=uuid4(),
            settings=_settings(),
        )
        assert no_instances.status_code == 503
        assert no_instances.detail == "No healthy backend instances available"
    finally:
        await empty_client.aclose()


@pytest.mark.asyncio
async def test_retry_attempt_limit_is_enforced():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(503)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        outcome = await forward_with_retries(
            method="GET",
            url_for_instance=_url_for_instance,
            headers={},
            body=b"",
            instances=_instances(1),
            client=client,
            redis=None,
            organization_id=uuid4(),
            service_id=uuid4(),
            settings=_settings(gateway_max_attempts=2),
        )
        assert calls == 2
        assert outcome.status_code == 503
        assert outcome.retry_count == 1
    finally:
        await client.aclose()


def test_retry_delay_uses_capped_exponential_backoff_and_jitter(monkeypatch):
    monkeypatch.setattr("app.core.retry_policy.random.uniform", lambda low, high: 0.25)
    assert retry_delay_seconds(
        2,
        base_delay_seconds=0.1,
        max_delay_seconds=0.5,
        jitter_seconds=0.25,
    ) == pytest.approx(0.45)
    assert retry_delay_seconds(
        8,
        base_delay_seconds=0.1,
        max_delay_seconds=0.5,
        jitter_seconds=0.25,
    ) == pytest.approx(0.75)


@pytest.mark.asyncio
async def test_event_batch_insert_ack_and_duplicate_delivery(test_engine):
    redis = _redis()
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False)
    worker = RequestEventWorker(redis, session_factory, "batch-worker", _settings())
    events = [_event(), _event()]
    message_ids = []
    try:
        for event in events:
            message_ids.append(
                await redis.xadd(REQUEST_EVENT_STREAM, event.stream_fields())
            )
        assert await worker.run_once() == 2
        assert int((await redis.xpending(REQUEST_EVENT_STREAM, REQUEST_EVENT_CONSUMER_GROUP))["pending"]) == 0

        duplicate = _event(event_id=events[0].event_id)
        duplicate_id = await redis.xadd(REQUEST_EVENT_STREAM, duplicate.stream_fields())
        message_ids.append(duplicate_id)
        assert await worker.run_once() == 1

        async with session_factory() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(RequestEventRecord)
                .where(RequestEventRecord.event_id == events[0].event_id)
            )
        assert count == 1
    finally:
        await redis.xdel(REQUEST_EVENT_STREAM, *message_ids)
        await redis.aclose()


@pytest.mark.asyncio
async def test_worker_recovers_crashed_consumer_pending_message(test_engine):
    redis = _redis()
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False)
    event = _event()
    message_id = None
    try:
        message_id = await redis.xadd(REQUEST_EVENT_STREAM, event.stream_fields())
        await ensure_request_event_consumer_group(redis)
        pending = await redis.xreadgroup(
            REQUEST_EVENT_CONSUMER_GROUP,
            "crashed-consumer",
            {REQUEST_EVENT_STREAM: ">"},
            count=1,
        )
        assert pending
        await asyncio.sleep(0.02)
        worker = RequestEventWorker(
            redis,
            session_factory,
            "recovery-consumer",
            _settings(request_event_claim_idle_ms=1),
        )
        assert await worker.run_once() == 1
        assert int((await redis.xpending(REQUEST_EVENT_STREAM, REQUEST_EVENT_CONSUMER_GROUP))["pending"]) == 0
        async with session_factory() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(RequestEventRecord)
                .where(RequestEventRecord.event_id == event.event_id)
            )
        assert count == 1
    finally:
        if message_id is not None:
            await redis.xdel(REQUEST_EVENT_STREAM, message_id)
        await redis.aclose()


@pytest.mark.asyncio
async def test_worker_recovers_after_database_commit_before_ack(
    test_engine, monkeypatch
):
    redis = _redis()
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False)
    event = _event()
    message_id = await redis.xadd(REQUEST_EVENT_STREAM, event.stream_fields())
    await ensure_request_event_consumer_group(redis)
    original_xack = redis.xack

    async def fail_ack(*args, **kwargs):
        raise ConnectionError("simulated worker crash after commit")

    monkeypatch.setattr(redis, "xack", fail_ack)
    first_worker = RequestEventWorker(
        redis,
        session_factory,
        "commit-before-crash",
        _settings(request_event_claim_idle_ms=1),
    )
    try:
        with pytest.raises(ConnectionError):
            await first_worker.run_once()
        async with session_factory() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(RequestEventRecord)
                .where(RequestEventRecord.event_id == event.event_id)
            )
        assert count == 1
        assert int((await redis.xpending(REQUEST_EVENT_STREAM, REQUEST_EVENT_CONSUMER_GROUP))["pending"]) == 1

        monkeypatch.setattr(redis, "xack", original_xack)
        await asyncio.sleep(0.02)
        second_worker = RequestEventWorker(
            redis,
            session_factory,
            "post-crash-recovery",
            _settings(request_event_claim_idle_ms=1),
        )
        assert await second_worker.run_once() == 1
        async with session_factory() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(RequestEventRecord)
                .where(RequestEventRecord.event_id == event.event_id)
            )
        assert count == 1
        assert int((await redis.xpending(REQUEST_EVENT_STREAM, REQUEST_EVENT_CONSUMER_GROUP))["pending"]) == 0
    finally:
        await redis.xack(
            REQUEST_EVENT_STREAM,
            REQUEST_EVENT_CONSUMER_GROUP,
            message_id,
        )
        await redis.xdel(REQUEST_EVENT_STREAM, message_id)
        await redis.delete(RequestEventWorker._retry_key(message_id))
        await redis.aclose()


@pytest.mark.asyncio
async def test_worker_acknowledges_only_after_commit_and_dead_letters_repeated_failure(
    test_engine, monkeypatch
):
    redis = _redis()
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False)
    event = _event()
    message_id = await redis.xadd(REQUEST_EVENT_STREAM, event.stream_fields())
    await ensure_request_event_consumer_group(redis)
    monkeypatch.setattr(
        worker_module,
        "insert_request_event_batch",
        lambda *args, **kwargs: _raise_database_failure(),
    )
    worker = RequestEventWorker(
        redis,
        session_factory,
        "failing-consumer",
        _settings(request_event_max_attempts=2),
    )
    try:
        claimed = await redis.xreadgroup(
            REQUEST_EVENT_CONSUMER_GROUP,
            "failing-consumer",
            {REQUEST_EVENT_STREAM: ">"},
            count=1,
        )
        entries = claimed[0][1]
        await worker.process_entries(entries)
        assert int((await redis.xpending(REQUEST_EVENT_STREAM, REQUEST_EVENT_CONSUMER_GROUP))["pending"]) == 1
        await worker.process_entries(entries)
        assert int((await redis.xpending(REQUEST_EVENT_STREAM, REQUEST_EVENT_CONSUMER_GROUP))["pending"]) == 0
        dead_letter = await redis.xrevrange(REQUEST_EVENT_DEAD_LETTER_STREAM, count=1)
        assert dead_letter
        fields = dead_letter[0][1]
        assert fields["event_id"] == str(event.event_id)
        assert fields["delivery_attempts"] == "2"
        assert fields["failure_category"] == "database_insert_failed"
        assert "authorization" not in fields
    finally:
        await redis.xdel(REQUEST_EVENT_STREAM, message_id)
        dead_ids = [
            item_id
            for item_id, fields in await redis.xrevrange(REQUEST_EVENT_DEAD_LETTER_STREAM, count=100)
            if fields.get("source_message_id") == message_id
        ]
        if dead_ids:
            await redis.xdel(REQUEST_EVENT_DEAD_LETTER_STREAM, *dead_ids)
        await redis.delete(f"{worker_module.REQUEST_EVENT_RETRY_PREFIX}:{message_id}")
        await redis.aclose()


async def _raise_database_failure():
    raise RuntimeError("simulated database failure")


@pytest.mark.asyncio
async def test_direct_event_write_is_idempotent_and_queue_stats_are_exposed(test_engine):
    redis = _redis()
    session_factory = async_sessionmaker(test_engine, expire_on_commit=False)
    event = _event()
    try:
        await publish_request_event(
            event,
            mode="direct",
            redis=redis,
            session_factory=session_factory,
            stream_maxlen=100,
        )
        await publish_request_event(
            event,
            mode="direct",
            redis=redis,
            session_factory=session_factory,
            stream_maxlen=100,
        )
        async with session_factory() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(RequestEventRecord)
                .where(RequestEventRecord.event_id == event.event_id)
            )
        assert count == 1
        before = await request_event_queue_stats(redis)
        stream_id = await redis.xadd(REQUEST_EVENT_STREAM, event.stream_fields())
        pending_message = await redis.xreadgroup(
            REQUEST_EVENT_CONSUMER_GROUP,
            "stats-consumer",
            {REQUEST_EVENT_STREAM: ">"},
            count=1,
        )
        assert pending_message
        dead_letter_id = await redis.xadd(
            REQUEST_EVENT_DEAD_LETTER_STREAM,
            {
                **event.stream_fields(),
                "source_message_id": stream_id,
                "failure_category": "test_failure",
                "delivery_attempts": "1",
            },
        )
        stats = await request_event_queue_stats(redis)
        assert set(stats) == {"stream_size", "pending_count", "dead_letter_count"}
        assert stats["stream_size"] == before["stream_size"] + 1
        assert stats["pending_count"] == before["pending_count"] + 1
        assert stats["dead_letter_count"] == before["dead_letter_count"] + 1
        await redis.xack(
            REQUEST_EVENT_STREAM,
            REQUEST_EVENT_CONSUMER_GROUP,
            pending_message[0][1][0][0],
        )
        await redis.xdel(
            REQUEST_EVENT_STREAM,
            stream_id,
            pending_message[0][1][0][0],
        )
        await redis.xdel(REQUEST_EVENT_DEAD_LETTER_STREAM, dead_letter_id)
    finally:
        await redis.aclose()


@pytest.mark.asyncio
async def test_queued_publisher_uses_configured_approximate_stream_bound():
    class RecordingRedis:
        def __init__(self):
            self.values = None

        async def xadd(self, name, fields, *, maxlen, approximate):
            self.values = (name, fields, maxlen, approximate)
            return "1-0"

    redis = RecordingRedis()
    await publish_request_event(
        _event(),
        mode="queued",
        redis=redis,
        session_factory=None,
        stream_maxlen=17,
    )
    assert redis.values is not None
    name, fields, maxlen, approximate = redis.values
    assert name == REQUEST_EVENT_STREAM
    assert fields["event_id"]
    assert maxlen == 17
    assert approximate is True


def test_request_event_redacts_request_headers_query_and_body():
    from starlette.requests import Request

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/gateway/catalog/products",
        "raw_path": b"/gateway/catalog/products",
        "query_string": b"access_token=query-secret&api_key=query-key&password=query-pass",
        "headers": [
            (b"authorization", b"Bearer header-secret"),
            (b"cookie", b"session=cookie-secret"),
            (b"x-api-key", b"api-key-secret"),
        ],
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
        "scheme": "http",
        "http_version": "1.1",
        "root_path": "",
        "state": {
            "correlation_id": "request-test",
            "started_at": time.monotonic(),
        },
        "route": SimpleNamespace(path="/gateway/{service_slug}/{path:path}"),
    }
    request = Request(scope, receive=lambda: None)
    event = build_request_event(request, 200, cache_hit=False)
    fields = event.stream_fields()
    assert set(fields) == {
        "event_id",
        "request_id",
        "timestamp",
        "tenant_id",
        "service_id",
        "endpoint",
        "method",
        "status_code",
        "latency_ms",
        "upstream_latency_ms",
        "cache_hit",
        "rate_limited",
        "instance_id",
        "retry_count",
        "error_category",
    }
    serialized = repr(fields)
    for secret in (
        "header-secret",
        "cookie-secret",
        "api-key-secret",
        "query-secret",
        "query-key",
        "query-pass",
    ):
        assert secret not in serialized
    assert event.endpoint == "/gateway/{service_slug}/{path:path}"


def _register_gateway(client, test_engine, suffix: str, capacity: int = 10):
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
        json={"name": "Part Five test key"},
    ).json()
    service = client.post(
        f"/api/v1/organizations/{organization['id']}/services",
        headers=auth_headers,
        json={
            "name": "Catalog",
            "slug": "catalog",
            "cache_enabled": True,
            "cache_ttl_seconds": 60,
        },
    ).json()
    policy = client.post(
        f"/api/v1/organizations/{organization['id']}/rate-limit-policies",
        headers=auth_headers,
        json={
            "name": "Part Five test quota",
            "algorithm": "fixed_window",
            "capacity": capacity,
            "time_window_seconds": 60,
            "service_id": service["id"],
        },
    ).json()
    instance = client.post(
        f"/api/v1/organizations/{organization['id']}/services/{service['id']}/instances",
        headers=auth_headers,
        json={
            "instance_name": "part5-backend",
            "base_url": "http://127.0.0.1:8001",
        },
    ).json()

    async def mark_healthy():
        async with test_engine.begin() as connection:
            await connection.execute(
                update(ServiceInstance)
                .where(ServiceInstance.id == UUID(instance["id"]))
                .values(health_status=HealthStatus.HEALTHY)
            )

    asyncio.run(mark_healthy())
    return auth_headers, organization, api_key, service, policy, instance


def test_queued_events_cover_cache_rate_limit_and_failed_auth(
    client, test_engine
):
    from app.main import app

    auth_headers, organization, api_key, service, policy, instance = _register_gateway(
        client,
        test_engine,
        "part5-queued-events",
        capacity=2,
    )
    redis = _redis()
    previous_redis = app.state.redis_client
    previous_mode = app.state.request_event_mode
    previous_http = app.state.http_client
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(503 if calls == 1 else 200, json={"calls": calls})

    app.state.redis_client = redis
    app.state.request_event_mode = "queued"
    app.state.http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler)
    )
    message_ids = []
    try:
        headers = {"X-API-Key": api_key["full_key"]}
        first = client.get(
            "/gateway/catalog/products?access_token=query-secret",
            headers={**headers, "X-Correlation-ID": "part5-first"},
        )
        second = client.get(
            "/gateway/catalog/products?access_token=query-secret",
            headers={**headers, "X-Correlation-ID": "part5-second"},
        )
        limited = client.get(
            "/gateway/catalog/products",
            headers={**headers, "X-Correlation-ID": "part5-limited"},
        )
        unauthorized = client.get(
            "/gateway/catalog/products",
            headers={
                "X-API-Key": "aps_invalid_secret",
                "X-Correlation-ID": "part5-unauthorized",
            },
        )
        assert (first.status_code, first.headers["X-Cache"]) == (200, "MISS")
        assert (second.status_code, second.headers["X-Cache"]) == (200, "HIT")
        assert limited.status_code == 429
        assert unauthorized.status_code == 401
        assert calls == 2
        assert first.headers["X-RateLimit-Remaining"] == "1"
        assert second.headers["X-RateLimit-Remaining"] == "0"

        entries = client.portal.call(redis.xrange, REQUEST_EVENT_STREAM)
        selected = [
            (message_id, fields)
            for message_id, fields in entries
            if fields.get("request_id", "").startswith("part5-")
        ]
        message_ids = [message_id for message_id, _ in selected]
        by_request = {fields["request_id"]: fields for _, fields in selected}
        assert len(by_request) == 4
        assert by_request["part5-first"]["cache_hit"] == "0"
        assert by_request["part5-second"]["cache_hit"] == "1"
        assert by_request["part5-limited"]["rate_limited"] == "1"
        assert by_request["part5-first"]["retry_count"] == "1"
        assert int(by_request["part5-first"]["upstream_latency_ms"]) >= 0
        assert by_request["part5-limited"]["status_code"] == "429"
        assert by_request["part5-unauthorized"]["status_code"] == "401"
        assert by_request["part5-first"]["tenant_id"] == organization["id"]
        assert by_request["part5-first"]["service_id"] == service["id"]
        assert "query-secret" not in repr(by_request["part5-first"])

        unauthorized_queue_stats = client.get("/api/v1/analytics/queue")
        assert unauthorized_queue_stats.status_code == 401
        queue_stats = client.get(
            "/api/v1/analytics/queue",
            headers=auth_headers,
        )
        assert queue_stats.status_code == 200
        assert {"stream_size", "pending_count", "dead_letter_count"} <= set(
            queue_stats.json()
        )
    finally:
        async def cleanup():
            if message_ids:
                await redis.xdel(REQUEST_EVENT_STREAM, *message_ids)
            rate_keys = [
                key
                async for key in redis.scan_iter(
                    match=f"api-sentinel:rate:{policy['id']}:*"
                )
            ]
            cache_keys = [
                key
                async for key in redis.scan_iter(
                    match=f"api-sentinel:cache:*:{organization['id']}:{service['id']}:*"
                )
            ]
            if rate_keys or cache_keys:
                await redis.delete(*(rate_keys + cache_keys))
            await redis.delete(
                f"api-sentinel:cache-namespace:{organization['id']}:{service['id']}"
            )
            await redis.delete(
                f"api-sentinel:rr:{organization['id']}:{service['id']}"
            )
            await redis.aclose()

        client.portal.call(cleanup)
        app.state.redis_client = previous_redis
        app.state.request_event_mode = previous_mode
        client.portal.call(app.state.http_client.aclose)
        app.state.http_client = previous_http


def test_event_publish_failure_does_not_change_gateway_response(
    client, test_engine, monkeypatch
):
    from app.main import app

    _, organization, api_key, service, policy, instance = _register_gateway(
        client,
        test_engine,
        "part5-publish-failure",
    )
    redis = _redis()
    previous_redis = app.state.redis_client
    previous_mode = app.state.request_event_mode
    app.state.redis_client = redis
    app.state.request_event_mode = "queued"
    previous_http = app.state.http_client
    app.state.http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200))
    )

    async def fail_xadd(*args, **kwargs):
        raise ConnectionError("simulated Redis publisher failure")

    monkeypatch.setattr(redis, "xadd", fail_xadd)
    try:
        response = client.get(
            "/gateway/catalog/products",
            headers={"X-API-Key": api_key["full_key"]},
        )
        assert response.status_code == 200
    finally:
        async def cleanup():
            await redis.delete(
                f"api-sentinel:circuit:{instance['id']}",
                f"api-sentinel:rr:{organization['id']}:{service['id']}",
                f"api-sentinel:cache-namespace:{organization['id']}:{service['id']}",
            )
            rate_keys = [
                key
                async for key in redis.scan_iter(
                    match=f"api-sentinel:rate:{policy['id']}:*"
                )
            ]
            cache_keys = [
                key
                async for key in redis.scan_iter(
                    match=f"api-sentinel:cache:*:{organization['id']}:{service['id']}:*"
                )
            ]
            if rate_keys or cache_keys:
                await redis.delete(*(rate_keys + cache_keys))
            await redis.aclose()

        client.portal.call(cleanup)
        app.state.redis_client = previous_redis
        app.state.request_event_mode = previous_mode
        client.portal.call(app.state.http_client.aclose)
        app.state.http_client = previous_http
