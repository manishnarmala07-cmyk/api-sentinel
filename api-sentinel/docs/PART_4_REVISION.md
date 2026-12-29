# API Sentinel - Part 4 Interview Revision

## 1. Implemented Features

Part 4 adds distributed traffic control:

- Fixed-window Redis counters
- Exact sliding-window Redis sorted sets
- Redis token buckets
- Service-over-organization policy precedence
- Per-API-key and organization/service quota isolation
- Configurable Redis failure behavior (fail-closed by default)
- HTTP 429 and retry metadata
- Tenant-isolated response caching
- Service cache configuration and namespace invalidation
- Cache hit, miss, and bypass headers
- Mock invocation counters and cache demonstration endpoints

## 2. Gateway Execution Order

```text
API key validation
  -> service resolution
  -> policy resolution
  -> quota consumption
  -> 429 if exceeded
  -> cache lookup for eligible GET
  -> healthy instance selection
  -> backend forwarding
  -> cache population
  -> response
```

Rate limiting happens before caching because cached responses are still API traffic and must consume quota.

## 3. Policy Resolution

The resolver uses deterministic precedence:

1. Active service-specific policy
2. Active organization-level policy
3. Built-in default of 100 requests per 60 seconds

Redis state keys include:

- Policy ID
- Rate-limit configuration fingerprint (algorithm, capacity, window, refill rate)
- Organization ID
- API key ID
- Service ID or organization scope

The fingerprint gives changed policy settings fresh state rather than reinterpreting existing counters. Redis server time is read inside each Lua script, keeping window/refill evaluation consistent across gateway workers.

## 4. Fixed Window

Fixed-window uses an integer counter in a key scoped to the current epoch-aligned window.

Behavior:

```text
window_id = floor(redis_time / window_seconds)
counter = INCR(key + ":" + window_id)
if first request: expire at the next window boundary
if counter <= capacity: allow
else reject
```

The Lua script computes Redis time, increments, and sets expiration atomically. As with fixed-window algorithms generally, a burst can occur at both ends of a boundary.

Advantages:

- Simple
- Fast
- O(1) memory and O(1) Redis operations

Limitations:

- A burst can occur at both ends of a boundary
- Example: a limit of 10 per minute can allow 20 requests in a short two-window boundary span

## 5. Sliding Window

Sliding-window uses a Redis sorted set.

For each request:

1. Remove scores older than `now - window`
2. Count remaining events
3. Reject if capacity is reached
4. Add a unique event ID if allowed
5. Set sorted-set expiry

Unique event IDs prevent simultaneous requests from overwriting one another.

Advantages:

- Smooth boundary behavior
- Precise rolling window

Trade-offs:

- O(n) memory where n is request volume in the window
- Removal and counting add Redis work

## 6. Token Bucket

A Redis hash stores:

- `tokens`
- `refill_at`

Each evaluation:

1. Read state
2. Calculate elapsed time
3. Add proportional tokens
4. Cap tokens at capacity
5. Consume one token if available
6. Persist the balance and refill timestamp

Token bucket supports bursts up to capacity while enforcing sustained refill rate.

Redis Lua makes refill and consumption atomic.

## 7. Redis Lua and Atomicity

The Lua scripts prevent partial read-modify-write races.

Redis executes each script as an atomic server-side operation. Multiple gateway workers cannot interleave individual script instructions.

The fixed-window script increments and sets expiration together. This prevents a counter from remaining indefinitely.

## 8. Redis Failure Strategy

Redis failures fail closed by default. Set `REDIS_RATE_LIMIT_FAILURE_STRATEGY=fail_open` to continue without enforcing quota; the gateway marks this with `X-RateLimit-Status: unavailable` and logs the Redis failure. This trades enforcement for availability.

The gateway returns HTTP `503` with:

```json
{
  "error": "gateway_error",
  "detail": "Rate limiting infrastructure unavailable"
}
```

Fail-open is explicitly configurable, not silent. A fail-open deployment can allow unbounded traffic while Redis is unavailable.

## 9. HTTP 429

Rejected requests return:

- `429 Too Many Requests`
- `Retry-After`
- `X-RateLimit-Limit`
- `X-RateLimit-Remaining`
- `X-RateLimit-Reset`

The reset and retry values are algorithm-appropriate estimates in seconds.

## 10. Response Caching

The cache uses cache-aside:

1. Look for a cached response
2. Return a hit without upstream traffic
3. On miss, request the backend
4. Store eligible successful responses

Cache keys include:

- Cache namespace and version
- Organization ID
- Service ID
- API key ID
- HTTP method
- Request path
- Complete query string
- `Accept`, `Accept-Language`, and `Accept-Encoding`

Duplicate query parameters are preserved by including the request query string.

## 11. Cache Eligibility

Initially only explicitly enabled:

- GET requests
- Successful 2xx responses
- Responses below the service and global limits

Responses are excluded for:

- Request `Cache-Control: no-cache` or `no-store`
- Response `Cache-Control: private`, `no-store`, or `no-cache`
- Set-Cookie
- Any response `Vary` header
- Non-GET methods
- Error responses
- Oversized responses
- Requests carrying Authorization or Cookie

The API key ID is included to avoid identity-sensitive leakage.

## 12. Cache Invalidation

The implementation uses namespace versioning:

```text
api-sentinel:cache-namespace:<organization>:<service>
```

Invalidation increments the namespace. Existing cache keys use the previous namespace and expire naturally.

Advantages:

- No blocking Redis `KEYS`
- No `FLUSHALL`
- Tenant/service bounded invalidation

Service updates and cache invalidate endpoints increment the namespace.

## 13. Cache Stampede

A cache stampede occurs when many requests miss the same key and each calls the backend.

The implementation has distributed lock helpers with `SET NX`, expiry, and ownership-safe release. They are infrastructure primitives ready for a future gateway integration.

**Deferred:** cache stampede protection is not implemented in the gateway forwarding path. Concurrent misses can each call the backend; the existing lock helpers are not wired into request coalescing and do not count as stampede protection.

## 14. Structured Metadata

Extended gateway logs include:

- Rate-limit allowed result
- Rate-limit policy ID
- Rate-limit algorithm
- Cache status
- Correlation ID
- Organization and API key identifiers
- Infrastructure error category

The API key secret is never logged.

## 15. Mock Backend

The mock backend includes:

- `GET /products`
- `GET /products/{id}`
- `GET /invocations`
- `POST /invocations/reset`
- `PATCH /products/{id}`
- `GET /non-cacheable`
- Configurable response delay through `MOCK_RESPONSE_DELAY_SECONDS`
- Invocation count in responses

## 16. Benchmark

Run:

```powershell
python scripts/part4_benchmark.py --api-key "<complete-api-key>" --requests 30
```

The script reports:

- Total requests
- Accepted and rejected request counts
- HTTP statuses
- Cache hits and misses
- Cache hit ratio
- Latest backend invocation counter when exposed in the response payload
- Average latency
- P95 latency

Use identical warm-up, delay, and request limits for cache-enabled comparisons. Report cold and warm cache separately.

## 17. Manual Demonstrations

Run the three standalone Redis-backed algorithm demonstrations:

```powershell
python -m scripts.part4_rate_limit_demo --algorithm fixed_window --capacity 5 --window-seconds 10 --requests 7
python -m scripts.part4_rate_limit_demo --algorithm sliding_window --capacity 5 --window-seconds 10 --requests 7
python -m scripts.part4_rate_limit_demo --algorithm token_bucket --capacity 5 --window-seconds 10 --refill-rate 5 --requests 7
```

Use `--wait-after-reject` to show a follow-up decision after the indicated retry period. For the cache flow, set `API_SENTINEL_API_KEY` and run:

```powershell
python scripts/part4_cache_demo.py --requests 3
```

The cache demonstration prints cache status, latency, and backend invocation information when the response exposes it. It can also exercise explicit invalidation with `--invalidate-url` and `API_SENTINEL_JWT`.

## 18. Automated Verification

Run the Part 4 tests with:

```powershell
pytest -q tests/test_part4.py
```

The Lua algorithm, concurrency, TTL, and cache-invalidation tests use real Redis logical database 15 with generated tenant/policy identifiers. They remove only their own keys and do not flush the database. Gateway tests cover service-over-organization policy precedence, quota consumption on cache hits, 429-before-upstream behavior, fail-open/fail-closed Redis errors, write invalidation, and cache eligibility exclusions.

## 19. Interview Questions

### Fixed window versus sliding window?

Fixed windows are easier and use less memory. Sliding windows are more accurate but require timestamp storage and more Redis work.

### Token bucket versus leaky bucket?

Token bucket allows bursts up to capacity while enforcing refill rate. Leaky bucket smooths output to a fixed drain rate.

### Why Lua scripts?

Lua keeps multi-step state changes atomic. That prevents concurrent gateway workers from overwriting or miscounting shared state.

### What is cache-aside?

The application checks cache, loads the backend on miss, then populates cache. The application owns cache consistency.

### Why include the organization in cache keys?

It prevents data from one tenant being returned to another tenant.

### What is fail-closed?

The gateway rejects traffic when enforcement infrastructure is unavailable because bypassing quotas could create uncontrolled abuse.

### What is cache stampede?

Many concurrent clients observe the same missing cache key and overload the backend. Distributed locking or request coalescing can reduce the fan-out.
