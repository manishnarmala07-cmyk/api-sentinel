from dataclasses import dataclass
from uuid import UUID, uuid4

from redis.asyncio import Redis

from app.core.logging import get_logger


logger = get_logger(__name__)

CIRCUIT_BEFORE_REQUEST_SCRIPT = """
local key = KEYS[1]
local probes_key = KEYS[2]
local recovery_ms = tonumber(ARGV[1])
local max_probes = tonumber(ARGV[2])
local probe_lease_ms = tonumber(ARGV[3])
local probe_token = ARGV[4]
local state = redis.call('HGET', key, 'state') or 'closed'
local generation = tonumber(redis.call('HGET', key, 'generation') or '0')
local previous = state

if state == 'open' then
  local time = redis.call('TIME')
  local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
  local opened_at = tonumber(redis.call('HGET', key, 'opened_at') or now)
  if now - opened_at < recovery_ms then
    return {0, state, generation, previous, ''}
  end
  state = 'half_open'
  generation = redis.call('HINCRBY', key, 'generation', 1)
  redis.call('HSET', key, 'state', state, 'opened_at', now, 'probe_count', 0)
  redis.call('DEL', probes_key)
end

if state == 'half_open' then
  local time = redis.call('TIME')
  local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
  redis.call('ZREMRANGEBYSCORE', probes_key, '-inf', now)
  local probes = redis.call('ZCARD', probes_key)
  if probes >= max_probes then
    return {0, state, generation, previous, ''}
  end
  redis.call('ZADD', probes_key, now + probe_lease_ms, probe_token)
  redis.call('PEXPIRE', probes_key, probe_lease_ms * 2)
  return {1, state, generation, previous, probe_token}
end

return {1, state, generation, previous, ''}
"""

CIRCUIT_RECORD_FAILURE_SCRIPT = """
local key = KEYS[1]
local probes_key = KEYS[2]
local expected_generation = tonumber(ARGV[1])
local threshold = tonumber(ARGV[2])
local probe_token = ARGV[3]
local state = redis.call('HGET', key, 'state') or 'closed'
local generation = tonumber(redis.call('HGET', key, 'generation') or '0')
local previous = state
if probe_token ~= '' then
  redis.call('ZREM', probes_key, probe_token)
end
if generation ~= expected_generation then
  return {state, state, generation}
end

if state == 'half_open' then
  local time = redis.call('TIME')
  local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
  redis.call('HSET', key, 'state', 'open', 'failures', threshold, 'opened_at', now, 'probe_count', 0)
  redis.call('DEL', probes_key)
  generation = redis.call('HINCRBY', key, 'generation', 1)
  return {'open', previous, generation}
end

if state ~= 'closed' then
  return {state, state, generation}
end

local failures = redis.call('HINCRBY', key, 'failures', 1)
if failures >= threshold then
  local time = redis.call('TIME')
  local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
  redis.call('HSET', key, 'state', 'open', 'opened_at', now, 'probe_count', 0)
  generation = redis.call('HINCRBY', key, 'generation', 1)
  return {'open', previous, generation}
end
return {'closed', previous, generation}
"""

CIRCUIT_RECORD_SUCCESS_SCRIPT = """
local key = KEYS[1]
local probes_key = KEYS[2]
local expected_generation = tonumber(ARGV[1])
local probe_token = ARGV[2]
local state = redis.call('HGET', key, 'state') or 'closed'
local generation = tonumber(redis.call('HGET', key, 'generation') or '0')
local previous = state
if probe_token ~= '' then
  redis.call('ZREM', probes_key, probe_token)
end
if generation ~= expected_generation then
  return {state, state, generation}
end

if state == 'half_open' then
  redis.call('HSET', key, 'state', 'closed', 'failures', 0, 'opened_at', 0, 'probe_count', 0)
  redis.call('DEL', probes_key)
  generation = redis.call('HINCRBY', key, 'generation', 1)
  return {'closed', previous, generation}
end

if state == 'closed' then
  redis.call('HSET', key, 'failures', 0)
end
return {state, previous, generation}
"""


@dataclass(frozen=True)
class CircuitPermit:
    allowed: bool
    state: str
    generation: int
    probe_token: str | None = None


class CircuitBreaker:
    def __init__(
        self,
        redis: Redis,
        *,
        enabled: bool,
        failure_threshold: int,
        recovery_seconds: float,
        half_open_max_probes: int,
        probe_lease_seconds: float,
    ) -> None:
        self.redis = redis
        self.enabled = enabled
        self.failure_threshold = failure_threshold
        self.recovery_ms = max(int(recovery_seconds * 1000), 1)
        self.half_open_max_probes = half_open_max_probes
        self.probe_lease_ms = max(int(probe_lease_seconds * 1000), 1)

    @staticmethod
    def key(instance_id: UUID) -> str:
        return f"api-sentinel:circuit:{{{instance_id}}}"

    @classmethod
    def probes_key(cls, instance_id: UUID) -> str:
        return f"{cls.key(instance_id)}:probes"

    async def acquire(self, instance_id: UUID) -> CircuitPermit:
        if not self.enabled:
            return CircuitPermit(True, "disabled", 0)
        token = str(uuid4())
        allowed, state, generation, previous, probe_token = await self.redis.eval(
            CIRCUIT_BEFORE_REQUEST_SCRIPT,
            2,
            self.key(instance_id),
            self.probes_key(instance_id),
            self.recovery_ms,
            self.half_open_max_probes,
            self.probe_lease_ms,
            token,
        )
        state = str(state)
        self._log_transition(instance_id, str(previous), state)
        return CircuitPermit(
            bool(int(allowed)),
            state,
            int(generation),
            str(probe_token) if probe_token else None,
        )

    async def record_success(self, instance_id: UUID, permit: CircuitPermit) -> str:
        if not self.enabled:
            return "disabled"
        state, previous, _ = await self.redis.eval(
            CIRCUIT_RECORD_SUCCESS_SCRIPT,
            2,
            self.key(instance_id),
            self.probes_key(instance_id),
            permit.generation,
            permit.probe_token or "",
        )
        state = str(state)
        self._log_transition(instance_id, str(previous), state)
        return state

    async def record_failure(self, instance_id: UUID, permit: CircuitPermit) -> str:
        if not self.enabled:
            return "disabled"
        state, previous, _ = await self.redis.eval(
            CIRCUIT_RECORD_FAILURE_SCRIPT,
            2,
            self.key(instance_id),
            self.probes_key(instance_id),
            permit.generation,
            self.failure_threshold,
            permit.probe_token or "",
        )
        state = str(state)
        self._log_transition(instance_id, str(previous), state)
        return state

    @staticmethod
    def _log_transition(instance_id: UUID, previous: str, state: str) -> None:
        if previous != state:
            logger.warning(
                "Circuit breaker state changed",
                extra={
                    "instance_id": str(instance_id),
                    "circuit_previous_state": previous,
                    "circuit_state": state,
                },
            )
