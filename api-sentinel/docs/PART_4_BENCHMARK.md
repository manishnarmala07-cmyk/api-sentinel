# API Sentinel - Part 4 Preliminary Cache Benchmark

## Environment

- Local Windows environment
- FastAPI gateway on port 8000
- Mock backend on port 8001
- Artificial mock response delay: 50 ms
- Redis and PostgreSQL via Docker Compose
- 30 identical gateway GET requests per run
- Cache warm-up included in the cache-enabled run

## Cache Enabled

Result:

- Requests: 30
- HTTP 200: 30
- Cache hits: 29
- Cache misses: 1
- Average latency: 38.94 ms
- P95 latency: 54.45 ms

## Cache Disabled

Result:

- Requests: 30
- HTTP 200: 30
- Cache hits: 0
- Cache misses: 0
- Cache status: BYPASS
- Average latency: 103.23 ms
- P95 latency: 117.36 ms

## Preliminary Result

Average latency reduction:

```text
(103.23 - 38.94) / 103.23 * 100 = 62.28%
```

P95 latency reduction:

```text
(117.36 - 54.45) / 117.36 * 100 = 53.60%
```

These numbers are functional local benchmark observations, not production performance claims.

The cache-enabled run combined one cold-cache miss and 29 warm-cache hits. The cache-disabled run used the same mock response delay and identical request count.
