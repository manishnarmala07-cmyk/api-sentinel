import asyncio
import time
from dataclasses import dataclass
from typing import Awaitable, Callable
from uuid import UUID

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.circuit_breaker import CircuitBreaker, CircuitPermit
from app.core.config import Settings
from app.core.destination_security import validate_destination
from app.core.gateway_routing import next_round_robin_index
from app.core.logging import get_logger
from app.core.retry_policy import RETRYABLE_STATUSES, request_is_retryable, retry_delay_seconds
from app.models.entities import ServiceInstance


logger = get_logger(__name__)


@dataclass(frozen=True)
class ForwardOutcome:
    response: httpx.Response | None
    instance: ServiceInstance | None
    status_code: int
    detail: str
    retry_count: int
    upstream_latency_ms: int
    error_category: str | None
    circuit_state: str


async def forward_with_retries(
    *,
    method: str,
    url_for_instance: Callable[[ServiceInstance], Awaitable[str]],
    headers: dict[str, str],
    body: bytes,
    instances: list[ServiceInstance],
    client: httpx.AsyncClient,
    redis: Redis | None,
    organization_id: UUID,
    service_id: UUID,
    settings: Settings,
) -> ForwardOutcome:
    if not instances:
        return ForwardOutcome(
            None, None, 503, "No healthy backend instances available", 0, 0,
            "no_healthy_instance", "open",
        )

    retryable = request_is_retryable(method, headers)
    max_attempts = settings.gateway_max_attempts if retryable else 1
    deadline = time.monotonic() + settings.gateway_retry_time_budget_seconds
    try:
        start_index = await asyncio.wait_for(
            next_round_robin_index(
                redis,
                organization_id,
                service_id,
                len(instances),
            ),
            timeout=max(deadline - time.monotonic(), 0.001),
        )
    except asyncio.TimeoutError:
        return ForwardOutcome(
            None, None, 504, "Backend retry time budget exhausted", 0, 0,
            "backend_timeout", "unavailable",
        )
    breaker = CircuitBreaker(
        redis,
        enabled=settings.circuit_breaker_enabled and redis is not None,
        failure_threshold=settings.circuit_breaker_failure_threshold,
        recovery_seconds=settings.circuit_breaker_recovery_seconds,
        half_open_max_probes=settings.circuit_breaker_half_open_max_probes,
        probe_lease_seconds=settings.circuit_breaker_probe_lease_seconds,
    ) if redis is not None else None

    attempts = 0
    retry_count = 0
    upstream_latency_ms = 0
    cursor = 0
    latest_instance: ServiceInstance | None = None
    latest_circuit_state = "unavailable" if breaker is None else "closed"
    last_outcome = ForwardOutcome(
        None, None, 503, "No healthy backend instances available", 0, 0,
        "no_healthy_instance", latest_circuit_state,
    )
    saw_open_circuit = False
    saw_destination_error = False

    while attempts < max_attempts:
        remaining_budget = deadline - time.monotonic()
        if remaining_budget <= 0:
            if attempts:
                break
            return ForwardOutcome(
                None, None, 504, "Backend retry time budget exhausted", 0,
                upstream_latency_ms, "backend_timeout", latest_circuit_state,
            )

        selected: tuple[ServiceInstance, str, CircuitPermit] | None = None
        for _ in range(len(instances)):
            if time.monotonic() >= deadline:
                break
            instance = instances[(start_index + cursor) % len(instances)]
            cursor += 1
            try:
                upstream_url = await asyncio.wait_for(
                    url_for_instance(instance),
                    timeout=max(deadline - time.monotonic(), 0.001),
                )
            except asyncio.TimeoutError:
                last_outcome = ForwardOutcome(
                    None, instance, 504, "Backend retry time budget exhausted",
                    retry_count, upstream_latency_ms, "backend_timeout",
                    latest_circuit_state,
                )
                break
            except ValueError:
                saw_destination_error = True
                last_outcome = ForwardOutcome(
                    None, instance, 502, "Disallowed backend destination",
                    retry_count, upstream_latency_ms, "destination_rejected",
                    latest_circuit_state,
                )
                continue

            permit = CircuitPermit(True, "unavailable", 0)
            if breaker is not None and breaker.enabled:
                try:
                    permit = await asyncio.wait_for(
                        breaker.acquire(instance.id),
                        timeout=max(deadline - time.monotonic(), 0.001),
                    )
                except (RedisError, asyncio.TimeoutError):
                    logger.exception(
                        "Circuit breaker Redis operation failed; bypassing breaker",
                        extra={
                            "organization_id": str(organization_id),
                            "service_id": str(service_id),
                            "instance_id": str(instance.id),
                            "error_category": "circuit_breaker_redis_unavailable",
                        },
                    )
                if not permit.allowed:
                    saw_open_circuit = True
                    latest_circuit_state = permit.state
                    continue
            selected = (instance, upstream_url, permit)
            break

        if selected is None:
            if time.monotonic() >= deadline:
                if attempts:
                    break
                return ForwardOutcome(
                    None, None, 504, "Backend retry time budget exhausted", 0,
                    upstream_latency_ms, "backend_timeout", latest_circuit_state,
                )
            if saw_destination_error and not saw_open_circuit and attempts == 0:
                return last_outcome
            return ForwardOutcome(
                None,
                latest_instance,
                503,
                "No backend instance is currently available",
                retry_count,
                upstream_latency_ms,
                "no_healthy_instance",
                latest_circuit_state,
            )

        instance, upstream_url, permit = selected
        remaining_budget = deadline - time.monotonic()
        if remaining_budget <= 0:
            if attempts:
                break
            return ForwardOutcome(
                None, None, 504, "Backend retry time budget exhausted", 0,
                upstream_latency_ms, "backend_timeout", latest_circuit_state,
            )
        latest_instance = instance
        latest_circuit_state = permit.state
        attempts += 1
        retry_count = attempts - 1
        attempt_timeout = max(remaining_budget, 0.001)
        attempt_started = time.monotonic()
        try:
            response = await asyncio.wait_for(
                client.request(
                    method,
                    upstream_url,
                    headers=headers,
                    content=body,
                    timeout=httpx.Timeout(
                        min(attempt_timeout, settings.gateway_read_timeout_seconds),
                        connect=min(attempt_timeout, settings.gateway_connect_timeout_seconds),
                    ),
                ),
                timeout=attempt_timeout,
            )
        except asyncio.CancelledError:
            upstream_latency_ms += int((time.monotonic() - attempt_started) * 1000)
            await _record_circuit_failure(breaker, instance, permit)
            raise
        except (httpx.TimeoutException, asyncio.TimeoutError):
            upstream_latency_ms += int((time.monotonic() - attempt_started) * 1000)
            await _record_circuit_failure(breaker, instance, permit)
            last_outcome = ForwardOutcome(
                None, instance, 504, "Backend request timed out", retry_count,
                upstream_latency_ms, "backend_timeout", permit.state,
            )
            if not retryable or attempts >= max_attempts:
                break
        except httpx.RequestError:
            upstream_latency_ms += int((time.monotonic() - attempt_started) * 1000)
            await _record_circuit_failure(breaker, instance, permit)
            last_outcome = ForwardOutcome(
                None, instance, 502, "Could not connect to backend", retry_count,
                upstream_latency_ms, "backend_connection", permit.state,
            )
            if not retryable or attempts >= max_attempts:
                break
        else:
            upstream_latency_ms += int((time.monotonic() - attempt_started) * 1000)
            if response.status_code >= 500:
                await _record_circuit_failure(breaker, instance, permit)
            else:
                await _record_circuit_success(breaker, instance, permit)
            last_outcome = ForwardOutcome(
                response,
                instance,
                response.status_code,
                "",
                retry_count,
                upstream_latency_ms,
                "backend_unavailable" if response.status_code >= 500 else None,
                permit.state,
            )
            if response.status_code not in RETRYABLE_STATUSES or not retryable:
                return last_outcome
            if attempts >= max_attempts:
                return last_outcome
            await response.aclose()

        delay = retry_delay_seconds(
            attempts,
            base_delay_seconds=settings.gateway_retry_base_delay_seconds,
            max_delay_seconds=settings.gateway_retry_max_delay_seconds,
            jitter_seconds=settings.gateway_retry_jitter_seconds,
        )
        remaining_budget = deadline - time.monotonic()
        if delay >= remaining_budget:
            break
        await asyncio.sleep(delay)

    return ForwardOutcome(
        last_outcome.response,
        last_outcome.instance or latest_instance,
        last_outcome.status_code,
        last_outcome.detail,
        retry_count,
        upstream_latency_ms,
        last_outcome.error_category,
        last_outcome.circuit_state,
    )


async def _record_circuit_failure(
    breaker: CircuitBreaker | None,
    instance: ServiceInstance,
    permit: CircuitPermit,
) -> None:
    if breaker is None or not breaker.enabled or permit.state == "unavailable":
        return
    try:
        await breaker.record_failure(instance.id, permit)
    except RedisError:
        logger.exception(
            "Circuit breaker failure update failed",
            extra={
                "instance_id": str(instance.id),
                "error_category": "circuit_breaker_redis_unavailable",
            },
        )


async def _record_circuit_success(
    breaker: CircuitBreaker | None,
    instance: ServiceInstance,
    permit: CircuitPermit,
) -> None:
    if breaker is None or not breaker.enabled or permit.state == "unavailable":
        return
    try:
        await breaker.record_success(instance.id, permit)
    except RedisError:
        logger.exception(
            "Circuit breaker success update failed",
            extra={
                "instance_id": str(instance.id),
                "error_category": "circuit_breaker_redis_unavailable",
            },
        )
