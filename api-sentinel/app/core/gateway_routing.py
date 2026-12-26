import asyncio
from collections import defaultdict
from uuid import UUID

from redis.asyncio import Redis


fallback_counters: dict[str, int] = defaultdict(int)
fallback_lock = asyncio.Lock()


def routing_key(organization_id: UUID, service_id: UUID) -> str:
    return f"api-sentinel:rr:{organization_id}:{service_id}"


async def next_round_robin_index(
    redis_client: Redis | None,
    organization_id: UUID,
    service_id: UUID,
    instance_count: int,
) -> int:
    if instance_count <= 0:
        raise ValueError("At least one backend instance is required")
    key = routing_key(organization_id, service_id)
    if redis_client is not None:
        try:
            counter = await redis_client.incr(key)
            return (counter - 1) % instance_count
        except Exception:
            pass

    async with fallback_lock:
        counter = fallback_counters[key] + 1
        fallback_counters[key] = counter
    return (counter - 1) % instance_count
