from dataclasses import dataclass
from enum import Enum
import hashlib
import json
from uuid import UUID, uuid4

from redis.asyncio import Redis


class RateLimitAlgorithm(str, Enum):
    FIXED_WINDOW = "fixed_window"
    SLIDING_WINDOW = "sliding_window"
    TOKEN_BUCKET = "token_bucket"


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_seconds: int
    retry_after_seconds: int
    policy_id: str
    algorithm: str


FIXED_WINDOW_SCRIPT = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2]) * 1000
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local window_id = math.floor(now / window_ms)
local window_key = key .. ':' .. window_id
local count = redis.call('INCR', window_key)
if count == 1 then
  local remaining_ms = window_ms - (now % window_ms)
  redis.call('PEXPIRE', window_key, math.max(math.ceil(remaining_ms), 1))
end
local ttl = redis.call('PTTL', window_key)
local reset = math.max(math.ceil(ttl / 1000), 0)
if count > capacity then
  return {0, capacity, 0, reset, reset}
end
return {1, capacity, math.max(capacity - count, 0), reset, 0}
"""

SLIDING_WINDOW_SCRIPT = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local window_seconds = tonumber(ARGV[2])
local window_ms = window_seconds * 1000
local event = ARGV[3]
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window_ms)
local count = redis.call('ZCARD', key)
if count >= capacity then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry = oldest[2] and math.max(math.ceil((tonumber(oldest[2]) + window_ms - now) / 1000), 0) or window_seconds
  redis.call('PEXPIRE', key, window_ms)
  return {0, capacity, 0, retry, retry}
end
redis.call('ZADD', key, now, event)
redis.call('PEXPIRE', key, window_ms)
count = redis.call('ZCARD', key)
local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local reset = oldest[2] and math.max(math.ceil((tonumber(oldest[2]) + window_ms - now) / 1000), 0) or 0
return {1, capacity, math.max(capacity - count, 0), reset, 0}
"""

TOKEN_BUCKET_SCRIPT = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill = tonumber(ARGV[2])
local window_ms = tonumber(ARGV[3]) * 1000
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local state = redis.call('HMGET', key, 'tokens', 'refill_at')
local tokens = tonumber(state[1])
local refill_at = tonumber(state[2])
if not tokens then tokens = capacity end
if not refill_at then refill_at = now end
local elapsed = math.max(now - refill_at, 0)
local added = elapsed * refill / window_ms
tokens = math.min(capacity, tokens + added)
local state_ttl = math.max(math.ceil(capacity * window_ms / refill) + window_ms, 1000)
if tokens < 1 then
  redis.call('HMSET', key, 'tokens', tokens, 'refill_at', now)
  redis.call('PEXPIRE', key, state_ttl)
  local retry = math.ceil((1 - tokens) * window_ms / refill / 1000)
  return {0, capacity, 0, retry, retry}
end
tokens = tokens - 1
redis.call('HMSET', key, 'tokens', tokens, 'refill_at', now)
redis.call('PEXPIRE', key, state_ttl)
return {1, capacity, math.floor(tokens), 0, 0}
"""


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    def _key(self, policy_id: UUID, organization_id: UUID, api_key_id: UUID, service_id: UUID | None) -> str:
        scope = str(service_id) if service_id else "organization"
        return f"api-sentinel:rate:{policy_id}:{organization_id}:{api_key_id}:{scope}"

    @staticmethod
    def _configuration_version(
        algorithm: str,
        capacity: int,
        window_seconds: int,
        refill_rate: int | None,
    ) -> str:
        config = json.dumps(
            [algorithm, capacity, window_seconds, refill_rate],
            separators=(",", ":"),
        )
        return hashlib.sha256(config.encode("utf-8")).hexdigest()[:16]

    async def evaluate(
        self,
        algorithm: str,
        policy_id: UUID,
        organization_id: UUID,
        api_key_id: UUID,
        service_id: UUID | None,
        capacity: int,
        window_seconds: int,
        refill_rate: int | None,
    ) -> RateLimitDecision:
        config_version = self._configuration_version(
            algorithm,
            capacity,
            window_seconds,
            refill_rate,
        )
        key = f"{self._key(policy_id, organization_id, api_key_id, service_id)}:{config_version}"
        if algorithm == "fixed_window":
            window = self.redis.register_script(FIXED_WINDOW_SCRIPT)
            result = await window(keys=[key], args=[capacity, window_seconds])
        elif algorithm == "sliding_window":
            window = self.redis.register_script(SLIDING_WINDOW_SCRIPT)
            event = str(uuid4())
            result = await window(keys=[key], args=[capacity, window_seconds, event])
        else:
            window = self.redis.register_script(TOKEN_BUCKET_SCRIPT)
            result = await window(keys=[key], args=[capacity, refill_rate or 0, window_seconds])

        allowed, limit, remaining, reset, retry = map(int, result)
        return RateLimitDecision(
            allowed=bool(allowed),
            limit=limit,
            remaining=max(remaining, 0),
            reset_seconds=max(reset, 0),
            retry_after_seconds=max(retry, 0),
            policy_id=str(policy_id),
            algorithm=algorithm,
        )
