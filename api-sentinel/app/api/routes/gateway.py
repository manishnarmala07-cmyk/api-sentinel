import time
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_database_session
from app.core.dependencies import verify_api_key
from app.core.destination_security import validate_destination
from app.core.gateway_routing import next_round_robin_index
from app.core.logging import get_logger
from app.models.entities import APIKey, HealthStatus, Service, ServiceInstance
from app.core.rate_limiting import RateLimiter
from app.core.rate_limit_policy_resolver import resolve_policy
from app.core.response_cache import CachedResponse, ResponseCache


router = APIRouter(prefix="/gateway", tags=["Gateway"])
logger = get_logger(__name__)

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}

INTERNAL_HEADERS = {
    "authorization",
    "cookie",
    "x-api-key",
    "x-correlation-id",
}


def forwarded_headers(request: Request, correlation_id: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for name, value in request.headers.items():
        normalized = name.lower()
        if normalized in HOP_BY_HOP_HEADERS or normalized in INTERNAL_HEADERS:
            continue
        headers[name] = value
    headers["X-Correlation-ID"] = correlation_id
    headers["X-Forwarded-For"] = request.client.host if request.client else ""
    headers["X-Forwarded-Proto"] = request.url.scheme
    return headers


def response_headers(headers: httpx.Headers) -> dict[str, str]:
    excluded = HOP_BY_HOP_HEADERS | {
        "content-encoding",
        "content-length",
        "x-backend-instance",
    }
    return {name: value for name, value in headers.multi_items() if name.lower() not in excluded}


async def get_gateway_context(
    session: AsyncSession,
    api_key: APIKey,
    service_slug: str,
) -> tuple[Service, list[ServiceInstance]]:
    result = await session.execute(
        select(Service).where(
            Service.organization_id == api_key.organization_id,
            Service.slug == service_slug,
        )
    )
    service = result.scalar_one_or_none()
    if service is None:
        raise GatewayHTTPError(404, "Service not found")
    if not service.is_active:
        raise GatewayHTTPError(503, "Service is inactive")

    result = await session.execute(
        select(ServiceInstance)
        .where(
            ServiceInstance.service_id == service.id,
            ServiceInstance.is_active.is_(True),
            ServiceInstance.health_status == HealthStatus.HEALTHY,
        )
        .order_by(ServiceInstance.created_at, ServiceInstance.id)
    )
    instances = list(result.scalars().all())
    return service, instances


class GatewayHTTPError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@router.api_route(
    "/{service_slug}/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
async def gateway(
    service_slug: str,
    path: str,
    request: Request,
    api_key: APIKey = Depends(verify_api_key),
    session: AsyncSession = Depends(get_database_session),
) -> Response:
    started = time.monotonic()
    correlation_id = getattr(request.state, "correlation_id", str(request.headers.get("X-Correlation-ID", "")))
    try:
        service, instances = await get_gateway_context(session, api_key, service_slug)

        redis_client = getattr(request.app.state, "redis_client", None)
        policy = await resolve_policy(session, api_key.organization_id, service.id)
        policy_id = policy.id if policy else UUID("00000000-0000-0000-0000-000000000001")
        algorithm = policy.algorithm.value if policy else "fixed_window"
        capacity = policy.capacity if policy else 100
        window_seconds = policy.time_window_seconds if policy else 60
        refill_rate = policy.refill_rate if policy else None

        try:
            decision = await RateLimiter(redis_client).evaluate(
                algorithm,
                policy_id,
                api_key.organization_id,
                api_key.id,
                service.id,
                capacity,
                window_seconds,
                refill_rate,
            )
        except Exception:
            logger.error(
                "Rate limiter infrastructure failure",
                extra={
                    "correlation_id": correlation_id,
                    "organization_id": str(api_key.organization_id),
                    "api_key_id": str(api_key.id),
                    "infrastructure_error_category": "redis_unavailable",
                },
            )
            return gateway_error_response(
                503,
                "Rate limiting infrastructure unavailable",
                correlation_id,
                started,
                api_key,
                service,
                None,
            )

        rate_headers = {
            "X-RateLimit-Limit": str(decision.limit),
            "X-RateLimit-Remaining": str(decision.remaining),
            "X-RateLimit-Reset": str(decision.reset_seconds),
            "X-Correlation-ID": correlation_id,
        }
        if not decision.allowed:
            logger.warning(
                "Request rate limited",
                extra={
                    "correlation_id": correlation_id,
                    "organization_id": str(api_key.organization_id),
                    "api_key_id": str(api_key.id),
                    "service_id": str(service.id),
                    "rate_limit_allowed": False,
                    "rate_limit_algorithm": decision.algorithm,
                    "rate_limit_policy_id": decision.policy_id,
                    "cache_status": "BYPASS",
                    "status_code": 429,
                },
            )
            return JSONResponse(
                status_code=429,
                headers={
                    **rate_headers,
                    "Retry-After": str(decision.retry_after_seconds),
                    "X-Cache": "BYPASS",
                },
                content={
                    "error": "rate_limit_exceeded",
                    "message": "Too many requests",
                    "policy_id": decision.policy_id,
                    "algorithm": decision.algorithm,
                    "retry_after": decision.retry_after_seconds,
                    "correlation_id": correlation_id,
                },
            )

        cache_status = "BYPASS"
        cache = ResponseCache(redis_client)
        cache_key = None
        settings = get_settings()
        cache_eligible = (
            request.method == "GET"
            and service.cache_enabled
            and "set-cookie" not in {name.lower() for name in request.headers}
        )
        if cache_eligible:
            try:
                namespace = await cache.namespace(api_key.organization_id, service.id)
                cache_key = cache.key(
                    api_key.organization_id,
                    service.id,
                    request.method,
                    f"/{path.lstrip('/')}",
                    request.url.query,
                    namespace,
                    api_key.id,
                )
                cached = await cache.get(cache_key)
                if cached is not None:
                    logger.info(
                        "Gateway cache hit",
                        extra={
                            "correlation_id": correlation_id,
                            "organization_id": str(api_key.organization_id),
                            "api_key_id": str(api_key.id),
                            "service_id": str(service.id),
                            "cache_status": "HIT",
                            "gateway_response_time_ms": int((time.monotonic() - started) * 1000),
                            "upstream_response_time_ms": 0,
                        },
                    )
                    headers = dict(cached.headers)
                    headers["X-Correlation-ID"] = correlation_id
                    headers["X-Cache"] = "HIT"
                    headers.update(rate_headers)
                    return Response(
                        content=cached.body,
                        status_code=cached.status_code,
                        headers=response_headers(httpx.Headers(headers)),
                        media_type=headers.get("content-type"),
                    )
                cache_status = "MISS"
            except Exception:
                cache_status = "BYPASS"

        if not instances:
            raise GatewayHTTPError(503, "No healthy backend instances available")
        index = await next_round_robin_index(
            getattr(request.app.state, "redis_client", None),
            api_key.organization_id,
            service.id,
            len(instances),
        )
        instance = instances[index]
        base_url = await validate_destination(instance.base_url)
        upstream_url = f"{base_url}/{path.lstrip('/')}"
        if request.url.query:
            upstream_url = f"{upstream_url}?{request.url.query}"

        settings = get_settings()
        body = await request.body()
        if len(body) > settings.gateway_max_request_bytes:
            return gateway_error_response(
                413,
                "Request body exceeds configured limit",
                correlation_id,
                started,
                api_key,
                service,
                None,
            )

        client: httpx.AsyncClient = request.app.state.http_client
        upstream_started = time.monotonic()
        try:
            upstream = await client.request(
                request.method,
                upstream_url,
                headers=forwarded_headers(request, correlation_id),
                content=body,
            )
        except httpx.TimeoutException:
            return gateway_error_response(
                504,
                "Backend request timed out",
                correlation_id,
                started,
                api_key,
                service,
                instance,
            )
        except httpx.RequestError:
            return gateway_error_response(
                502,
                "Could not connect to backend",
                correlation_id,
                started,
                api_key,
                service,
                instance,
            )

        upstream_time_ms = int((time.monotonic() - upstream_started) * 1000)
        content = upstream.content
        if len(content) > settings.gateway_max_response_bytes:
            return gateway_error_response(
                502,
                "Backend response exceeds configured limit",
                correlation_id,
                started,
                api_key,
                service,
                instance,
            )

        if cache_status == "MISS" and cache_key is not None:
            upstream_headers = {name.lower(): value for name, value in upstream.headers.multi_items()}
            cache_control = upstream_headers.get("cache-control", "")
            is_private = "private" in cache_control.lower() or "no-store" in cache_control.lower()
            vary = upstream_headers.get("vary")
            has_set_cookie = "set-cookie" in upstream_headers
            cacheable = (
                200 <= upstream.status_code < 300
                and len(content) <= min(service.max_cacheable_response_bytes, settings.gateway_cache_max_response_bytes)
                and not is_private
                and not has_set_cookie
                and vary is None
            )
            if cacheable:
                safe_headers = response_headers(upstream.headers)
                await cache.set(
                    cache_key,
                    CachedResponse(
                        status_code=upstream.status_code,
                        body=content,
                        headers=safe_headers,
                        created_at=time.time(),
                    ),
                    service.cache_ttl_seconds,
                )
            else:
                cache_status = "BYPASS"

        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.info(
            "Gateway request routed",
            extra={
                "correlation_id": correlation_id,
                "organization_id": str(api_key.organization_id),
                "api_key_id": str(api_key.id),
                "service_id": str(service.id),
                "instance_id": str(instance.id),
                "method": request.method,
                "path": f"/gateway/{service_slug}/{path}",
                "status_code": upstream.status_code,
                "gateway_response_time_ms": elapsed_ms,
                "upstream_response_time_ms": upstream_time_ms,
                "routing_outcome": "forwarded",
                "rate_limit_allowed": True,
                "rate_limit_algorithm": decision.algorithm,
                "rate_limit_policy_id": decision.policy_id,
                "cache_status": cache_status,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )
        headers = response_headers(upstream.headers)
        headers["X-Correlation-ID"] = correlation_id
        headers["X-Backend-Instance"] = instance.instance_name
        headers["X-Cache"] = cache_status
        headers.update({name: value for name, value in rate_headers.items() if name != "X-Correlation-ID"})
        return Response(
            content=content if request.method != "HEAD" else None,
            status_code=upstream.status_code,
            headers=headers,
            media_type=upstream.headers.get("content-type"),
        )
    except GatewayHTTPError as exc:
        return gateway_error_response(
            exc.status_code,
            exc.detail,
            correlation_id,
            started,
            api_key,
            None,
            None,
        )
    except ValueError:
        return gateway_error_response(
            502,
            "Disallowed backend destination",
            correlation_id,
            started,
            api_key,
            None,
            None,
        )


def gateway_error_response(
    status_code: int,
    detail: str,
    correlation_id: str,
    started: float,
    api_key: APIKey,
    service: Service | None,
    instance: ServiceInstance | None,
) -> JSONResponse:
    elapsed_ms = int((time.monotonic() - started) * 1000)
    logger.warning(
        "Gateway request failed",
        extra={
            "correlation_id": correlation_id,
            "organization_id": str(api_key.organization_id),
            "api_key_id": str(api_key.id),
            "service_id": str(service.id) if service else "-",
            "instance_id": str(instance.id) if instance else "-",
            "status_code": status_code,
            "gateway_response_time_ms": elapsed_ms,
            "routing_outcome": "error",
            "error_category": detail,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )
    return JSONResponse(
        status_code=status_code,
        content={
            "error": "gateway_error",
            "detail": detail,
            "correlation_id": correlation_id,
        },
        headers={"X-Correlation-ID": correlation_id},
    )
