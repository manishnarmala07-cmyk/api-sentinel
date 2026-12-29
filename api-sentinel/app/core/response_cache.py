import hashlib
import json
from dataclasses import dataclass
from uuid import UUID

from redis.asyncio import Redis


@dataclass(frozen=True)
class CachedResponse:
    status_code: int
    body: bytes
    headers: dict[str, str]
    created_at: float


class ResponseCache:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    def key(
        self,
        organization_id: UUID,
        service_id: UUID,
        method: str,
        path: str,
        query: str,
        version: str = "v1",
        api_key_id: UUID | None = None,
        vary_headers: dict[str, str] | None = None,
    ) -> str:
        vary = json.dumps(vary_headers or {}, sort_keys=True, separators=(",", ":"))
        identity = f"{api_key_id or 'anonymous'}|{method.upper()}|{path}|{query}|{vary}"
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        return f"api-sentinel:cache:{version}:{organization_id}:{service_id}:{digest}"

    def service_namespace_key(self, organization_id: UUID, service_id: UUID) -> str:
        return f"api-sentinel:cache-namespace:{organization_id}:{service_id}"

    async def namespace(self, organization_id: UUID, service_id: UUID) -> str:
        key = self.service_namespace_key(organization_id, service_id)
        value = await self.redis.get(key)
        if value:
            return value
        await self.redis.set(key, "1", nx=True)
        return await self.redis.get(key) or "1"

    async def invalidate_service(self, organization_id: UUID, service_id: UUID) -> None:
        key = self.service_namespace_key(organization_id, service_id)
        await self.redis.incr(key)

    async def get(self, key: str) -> CachedResponse | None:
        raw = await self.redis.get(key)
        if not raw:
            return None
        data = json.loads(raw)
        return CachedResponse(
            status_code=int(data["status_code"]),
            body=data["body"].encode("latin1"),
            headers=data["headers"],
            created_at=float(data["created_at"]),
        )

    async def set(self, key: str, response: CachedResponse, ttl_seconds: int) -> None:
        data = {
            "status_code": response.status_code,
            "body": response.body.decode("latin1"),
            "headers": response.headers,
            "created_at": response.created_at,
        }
        await self.redis.set(key, json.dumps(data), ex=ttl_seconds)

    async def acquire_lock(self, key: str, owner: str, ttl_seconds: int = 5) -> bool:
        return await self.redis.set(f"{key}:lock", owner, nx=True, ex=ttl_seconds)

    async def release_lock(self, key: str, owner: str) -> None:
        script = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) else return 0 end"
        await self.redis.eval(script, 1, f"{key}:lock", owner)
