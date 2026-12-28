# API Sentinel - Part 4 Interview Revision

## 1. Implemented Features

Part 4 adds distributed traffic control:

- Fixed-window Redis counters
- Exact sliding-window Redis sorted sets
- Redis token buckets
- Service-over-organization policy precedence
- Per-API-key and per-organization/service quota isolation
- Fail-closed Redis failure handling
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
- Organization ID
- API key ID
- Service ID or organization scope

Policy changes use the policy ID in the key, preventing one policy change from silently reinterpreting old state.

## 4. Fixed Window

Fixed-window uses an Redis key containing an integer counter.

Behavior:

```text
counter = INCR(key)
if first request: EXPIRE(key, window)
if counter <= capacity: allow
else reject
```

The Lua script performs increment and expiration atomically.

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

Redis failures fail closed.

The gateway returns HTTP `503` with:

```json
{
  "error": "gateway_error",
  "detail": "Rate limiting infrastructure unavailable"
}
```

This is safer than fail-open for public access. A silent fail-open implementation could allow unbounded abuse.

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

Duplicate query parameters are preserved by using the original normalized request query.

## 11. Cache Eligibility

Initially only explicitly enabled:

- GET requests
- Successful 2xx responses
- Responses below the service and global limits

Responses are excluded for:

- Private or no-store cache control
- Set-Cookie
- Vary headers
- Non-GET methods
- Error responses
- Oversized responses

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

For the current implementation, stampede prevention is not placed in the forwarding path because the lock would require carefully coordinated cache-miss waiting and test coverage.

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
- HTTP statuses
- Cache hits and misses
- Average latency
- P95 latency

Use identical warm-up, delay, and request limits for cache-enabled comparisons. Report cold and warm cache separately.

## 17. Interview Questions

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
