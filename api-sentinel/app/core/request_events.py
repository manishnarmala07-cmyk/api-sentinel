import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.entities import RequestEventRecord


REQUEST_EVENT_STREAM = "api-sentinel:request-events"
REQUEST_EVENT_DEAD_LETTER_STREAM = "api-sentinel:request-events:dead-letter"
REQUEST_EVENT_CONSUMER_GROUP = "api-sentinel-request-event-workers"
REQUEST_EVENT_RETRY_PREFIX = "api-sentinel:request-events:attempts"

SAFE_ERROR_CATEGORIES = {
    "backend_bad_gateway",
    "backend_connection",
    "backend_timeout",
    "backend_unavailable",
    "destination_rejected",
    "gateway_error",
    "no_healthy_instance",
    "rate_limited",
    "request_too_large",
    "response_too_large",
}


@dataclass(frozen=True)
class RequestEvent:
    event_id: UUID
    request_id: str
    timestamp: datetime
    tenant_id: UUID | None
    service_id: UUID | None
    endpoint: str
    method: str
    status_code: int
    latency_ms: int
    upstream_latency_ms: int | None
    cache_hit: bool
    rate_limited: bool
    instance_id: UUID | None
    retry_count: int
    error_category: str | None

    def stream_fields(self) -> dict[str, str]:
        return {
            "event_id": str(self.event_id),
            "request_id": self.request_id,
            "timestamp": self.timestamp.isoformat(),
            "tenant_id": str(self.tenant_id) if self.tenant_id else "",
            "service_id": str(self.service_id) if self.service_id else "",
            "endpoint": self.endpoint,
            "method": self.method,
            "status_code": str(self.status_code),
            "latency_ms": str(self.latency_ms),
            "upstream_latency_ms": (
                str(self.upstream_latency_ms) if self.upstream_latency_ms is not None else ""
            ),
            "cache_hit": "1" if self.cache_hit else "0",
            "rate_limited": "1" if self.rate_limited else "0",
            "instance_id": str(self.instance_id) if self.instance_id else "",
            "retry_count": str(self.retry_count),
            "error_category": self.error_category or "",
        }

    @classmethod
    def from_stream_fields(cls, fields: dict[str, Any]) -> "RequestEvent":
        def optional_uuid(name: str) -> UUID | None:
            value = fields.get(name)
            return UUID(str(value)) if value else None

        def optional_int(name: str) -> int | None:
            value = fields.get(name)
            return int(value) if value not in (None, "") else None

        raw_timestamp = fields["timestamp"]
        timestamp = (
            raw_timestamp
            if isinstance(raw_timestamp, datetime)
            else datetime.fromisoformat(str(raw_timestamp))
        )
        error_category = str(fields.get("error_category") or "")[:100] or None
        if error_category not in SAFE_ERROR_CATEGORIES:
            error_category = None
        return cls(
            event_id=UUID(str(fields["event_id"])),
            request_id=str(fields["request_id"])[:128],
            timestamp=timestamp,
            tenant_id=optional_uuid("tenant_id"),
            service_id=optional_uuid("service_id"),
            endpoint=str(fields["endpoint"])[:512],
            method=str(fields["method"])[:16],
            status_code=int(fields["status_code"]),
            latency_ms=int(fields["latency_ms"]),
            upstream_latency_ms=optional_int("upstream_latency_ms"),
            cache_hit=str(fields["cache_hit"]).lower() in {"1", "true"},
            rate_limited=str(fields["rate_limited"]).lower() in {"1", "true"},
            instance_id=optional_uuid("instance_id"),
            retry_count=int(fields["retry_count"]),
            error_category=error_category,
        )

    def database_values(self) -> dict[str, Any]:
        return {
            "id": uuid4(),
            "event_id": self.event_id,
            "request_id": self.request_id,
            "timestamp": self.timestamp,
            "tenant_id": self.tenant_id,
            "service_id": self.service_id,
            "endpoint": self.endpoint,
            "method": self.method,
            "status_code": self.status_code,
            "latency_ms": self.latency_ms,
            "upstream_latency_ms": self.upstream_latency_ms,
            "cache_hit": self.cache_hit,
            "rate_limited": self.rate_limited,
            "instance_id": self.instance_id,
            "retry_count": self.retry_count,
            "error_category": self.error_category,
        }


def _optional_uuid(value: Any) -> UUID | None:
    if value is None:
        return None
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def build_request_event(
    request: Request,
    status_code: int,
    *,
    cache_hit: bool,
) -> RequestEvent:
    state = request.state
    route = request.scope.get("route")
    endpoint = getattr(route, "path", "unmatched")
    started_at = getattr(state, "started_at", time.monotonic())
    error_category = getattr(state, "error_category", None)
    if error_category not in SAFE_ERROR_CATEGORIES:
        error_category = None
    if status_code >= 500 and error_category is None:
        error_category = "gateway_error"
    return RequestEvent(
        event_id=uuid4(),
        request_id=str(getattr(state, "correlation_id", "unknown"))[:128],
        timestamp=datetime.now(timezone.utc),
        tenant_id=_optional_uuid(getattr(state, "tenant_id", None)),
        service_id=_optional_uuid(getattr(state, "service_id", None)),
        endpoint=str(endpoint)[:512],
        method=request.method[:16],
        status_code=status_code,
        latency_ms=max(int((time.monotonic() - started_at) * 1000), 0),
        upstream_latency_ms=getattr(state, "upstream_latency_ms", None),
        cache_hit=cache_hit,
        rate_limited=bool(getattr(state, "rate_limited", False)),
        instance_id=_optional_uuid(getattr(state, "instance_id", None)),
        retry_count=max(int(getattr(state, "retry_count", 0)), 0),
        error_category="rate_limited" if status_code == 429 else error_category,
    )


async def publish_request_event(
    event: RequestEvent,
    *,
    mode: str,
    redis: Redis,
    session_factory: async_sessionmaker[AsyncSession],
    stream_maxlen: int,
) -> None:
    if mode == "queued":
        await redis.xadd(
            REQUEST_EVENT_STREAM,
            event.stream_fields(),
            maxlen=stream_maxlen,
            approximate=True,
        )
        return
    if mode != "direct":
        raise ValueError(f"Unsupported request event mode: {mode}")
    async with session_factory() as session:
        async with session.begin():
            await insert_request_event_batch(session, [event])


async def insert_request_event_batch(
    session: AsyncSession,
    events: list[RequestEvent],
) -> None:
    if not events:
        return
    values = [event.database_values() for event in events]
    dialect_name = session.bind.dialect.name if session.bind is not None else ""
    if dialect_name == "postgresql":
        statement = postgresql_insert(RequestEventRecord).values(values)
    elif dialect_name == "sqlite":
        statement = sqlite_insert(RequestEventRecord).values(values)
    else:
        raise RuntimeError(f"Unsupported database dialect for request events: {dialect_name}")
    await session.execute(
        statement.on_conflict_do_nothing(index_elements=[RequestEventRecord.event_id])
    )


async def ensure_request_event_consumer_group(redis: Redis) -> None:
    try:
        await redis.xgroup_create(
            REQUEST_EVENT_STREAM,
            REQUEST_EVENT_CONSUMER_GROUP,
            id="0-0",
            mkstream=True,
        )
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def request_event_queue_stats(redis: Redis) -> dict[str, int]:
    await ensure_request_event_consumer_group(redis)
    stream_size, dead_letter_count, pending = await asyncio.gather(
        redis.xlen(REQUEST_EVENT_STREAM),
        redis.xlen(REQUEST_EVENT_DEAD_LETTER_STREAM),
        redis.xpending(REQUEST_EVENT_STREAM, REQUEST_EVENT_CONSUMER_GROUP),
    )
    return {
        "stream_size": int(stream_size),
        "pending_count": int(pending.get("pending", 0)),
        "dead_letter_count": int(dead_letter_count),
    }
