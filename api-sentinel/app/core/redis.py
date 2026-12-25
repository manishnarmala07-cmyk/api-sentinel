from functools import lru_cache

from redis.asyncio import Redis

from app.core.config import get_settings


@lru_cache
def get_redis_client() -> Redis:
    settings = get_settings()
    return Redis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


async def check_redis() -> bool:
    try:
        return await get_redis_client().ping()
    except Exception:
        return False


async def close_redis(client: Redis | None = None) -> None:
    if client is not None:
        await client.aclose()
