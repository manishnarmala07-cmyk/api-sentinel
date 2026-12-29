# API Sentinel - Part 5 Interview Revision

## 1. Scope and architecture

Part 5 keeps the existing FastAPI gateway and adds resilience around its current forwarding path. Request analytics are recorded for `/gateway/*` requests; control-plane calls and health probes are not sent to the request-event stream.

```text
client
  -> API-key validation and one quota evaluation
  -> cache lookup
  -> healthy-instance selection
  -> Redis circuit-breaker permit
  -> bounded request attempts with backoff
  -> response
  -> redacted request event (Redis Stream by default)
  -> independent consumer-group worker
  -> PostgreSQL request_events batch
  -> XACK after database commit
```

The default `REQUEST_EVENT_MODE=queued` removes PostgreSQL event writes from the gateway path. `REQUEST_EVENT_MODE=direct` deliberately writes to PostgreSQL synchronously for later request-path comparisons.

## 2. Circuit breaker

Each backend instance has shared Redis state:

```text
closed --failure threshold reached--> open
open --recovery interval elapsed--> half-open
half-open --probe succeeds--> closed
half-open --probe fails--> open
```

Redis Lua scripts make state checks, transitions, generation changes, and probe admission atomic across gateway processes. State keys include the globally unique instance UUID. Half-open probe leases are stored in a Redis sorted set; abandoned probes expire so a crashed gateway cannot permanently consume every probe slot. A response from an old generation cannot overwrite a newer state transition.

Settings:

| Environment variable | Default | Meaning |
|---|---:|---|
| `CIRCUIT_BREAKER_ENABLED` | `true` | Enable shared breaker checks |
| `CIRCUIT_BREAKER_FAILURE_THRESHOLD` | `5` | Consecutive communication/5xx failures before opening |
| `CIRCUIT_BREAKER_RECOVERY_SECONDS` | `30` | Minimum open duration |
| `CIRCUIT_BREAKER_HALF_OPEN_MAX_PROBES` | `1` | Concurrent probes admitted in half-open |
| `CIRCUIT_BREAKER_PROBE_LEASE_SECONDS` | `60` | Lease for an in-flight half-open probe; keep above the gateway retry budget |

Network errors, timeouts, and 5xx responses count as failures. Responses below 500 show that the backend is reachable and reset closed-state failures. Breaker state changes are logged with the instance ID and old/new states. If Redis breaker operations fail, the gateway logs the failure and bypasses the breaker for availability; quota enforcement retains its separate configured Redis failure behavior.

## 3. Retry strategy and gateway errors

`GET`, `HEAD`, and `OPTIONS` requests are retryable. Other methods are retried only when the client provides a non-empty `Idempotency-Key`; that header is forwarded to the backend. The gateway reads the request body once and reuses it for permitted attempts.

Retries are attempted for connection/request errors, timeouts, and backend statuses `500`, `502`, `503`, or `504`. Candidate instances are traversed from the current round-robin position, so a different available instance is preferred before reusing one. Circuit-open instances are skipped. Each client request consumes quota once; internal retries do not re-evaluate or charge the rate limiter.

```text
delay = min(base_delay * 2 ** (failed_attempt - 1), max_delay)
         + random_jitter
```

The overall retry deadline bounds forwarding attempts and backoff. `GATEWAY_MAX_ATTEMPTS` means total attempts, including the first request.

| Setting | Default |
|---|---:|
| `GATEWAY_MAX_ATTEMPTS` | `3` |
| `GATEWAY_RETRY_BASE_DELAY_SECONDS` | `0.1` |
| `GATEWAY_RETRY_MAX_DELAY_SECONDS` | `1.0` |
| `GATEWAY_RETRY_JITTER_SECONDS` | `0.1` |
| `GATEWAY_RETRY_TIME_BUDGET_SECONDS` | `5.0` |

When no healthy or permitted instance is available, the gateway returns a clear `503`. Exhausted connection failures return `502`; exhausted timeouts return `504`. A final backend response is returned as received. Error bodies do not disclose destination URLs or exception text.

## 4. Request event format and redaction

The gateway creates one event for each `/gateway/*` response, including cache hits, gateway rate-limit rejections, failed authentication, and forwarding errors. The stream event contains:

| Field | Description |
|---|---|
| `event_id` | Unique UUID used for database idempotency |
| `request_id` | Gateway correlation ID |
| `timestamp` | UTC event time |
| `tenant_id`, `service_id`, `instance_id` | UUIDs, empty when unavailable |
| `endpoint`, `method` | Matched route template and HTTP method |
| `status_code` | Client-visible status |
| `latency_ms`, `upstream_latency_ms` | Gateway and summed upstream-attempt durations |
| `cache_hit`, `rate_limited` | Boolean outcome flags |
| `retry_count` | Number of internal retries actually made |
| `error_category` | Allowlisted category, never exception text |

Request headers, cookies, bodies, and query strings are not copied to the event. The endpoint uses the route template rather than the concrete path. This excludes authorization credentials, API keys, cookie values, and sensitive query parameters by construction. The correlation ID is retained for tracing.

If `XADD` or direct database publication fails, the middleware logs the publication failure and preserves the gateway response. In queued mode, this means that particular event can be lost if Redis is unavailable; client traffic is not failed just to report analytics.

## 5. Redis Streams worker and delivery semantics

The worker is started independently:

```powershell
python -m app.workers.request_event_worker
```

It creates/uses a consumer group, first reclaims sufficiently idle pending entries with `XAUTOCLAIM`, then reads new entries with `XREADGROUP`. Each batch is inserted in one database transaction. It sends `XACK` only after the transaction commits.

Delivery is **at least once**, not exactly once. A worker may commit a batch and crash before `XACK`; Redis will redeliver it. `request_events.event_id` has a unique constraint, and batch inserts use conflict-ignore semantics, so replay does not create a duplicate row. The database and Redis do not share a distributed transaction; the pending list is the recovery mechanism between them.

Database or malformed-event failures leave messages pending and increment a per-message attempt counter. At `REQUEST_EVENT_MAX_ATTEMPTS`, the worker writes a sanitized copy to the dead-letter stream and acknowledges the original only after the dead-letter write succeeds. Dead-letter records include a failure category and source message ID. They should be inspected and replayed or discarded operationally; no dashboard or automatic replay UI is included.

Important implementation:

- [circuit_breaker.py](../app/core/circuit_breaker.py): atomic Redis state and half-open probe leases
- [gateway_resilience.py](../app/core/gateway_resilience.py): instance selection, circuit permits, retries, and time budget
- [retry_policy.py](../app/core/retry_policy.py): retry eligibility and backoff
- [request_events.py](../app/core/request_events.py): event schema, serialization, direct writes, queue stats, and consumer-group setup
- [request_event_worker.py](../app/workers/request_event_worker.py): batch insert, reclaim, ack, and dead-letter processing
- [analytics.py](../app/api/routes/analytics.py): authenticated queue statistics
- [0b5f7638945a_add_asynchronous_request_events.py](../alembic/versions/0b5f7638945a_add_asynchronous_request_events.py): additive table/index migration

## 6. Backpressure, retention, and trade-offs

`REQUEST_EVENT_STREAM_MAXLEN` bounds the primary stream using Redis approximate `MAXLEN ~` trimming. `REQUEST_EVENT_DEAD_LETTER_MAXLEN` bounds the dead-letter stream similarly. Approximate trimming may exceed the requested length by Redis stream-node granularity.

Trimming is a deliberate storage/backpressure trade-off: when the producer outpaces the worker, the oldest entries can be removed, including entries that have not yet been processed. At-least-once recovery applies only while a message remains in the stream. Operators should monitor queue size, pending count, and dead-letter count, and size Redis retention for expected worker outages. Direct mode avoids stream backlog but puts database latency on the gateway path.

Queue statistics are available to authenticated users:

```powershell
$env:API_SENTINEL_JWT="<user-access-token>"
Invoke-RestMethod -Headers @{ Authorization = "Bearer $env:API_SENTINEL_JWT" } `
  http://127.0.0.1:8000/api/v1/analytics/queue
```

The response contains `stream_size`, `pending_count`, and `dead_letter_count`.

## 7. Migration and tests

The event table is added by a new Alembic revision; previously applied migrations are left unchanged:

```powershell
alembic upgrade head
alembic current
```

Part 5 tests use real Redis logical database 15 for Lua atomicity and Streams. They use generated IDs and remove only test-owned messages/keys; they do not flush Redis. Database tests use the existing isolated SQLite test engine.

```powershell
pytest -q tests/test_part5.py
pytest -q
```

## 8. PowerShell fault/recovery demonstration

Prerequisites:

1. Apply the migration, start PostgreSQL and Redis, then start the gateway.
2. Register one service with two healthy mock instances, one at `127.0.0.1:8001` and one at `127.0.0.1:8002`. Have a valid gateway API key and a user JWT for queue statistics.
3. For a faster demonstration, configure these values in `.env` and restart the gateway:

```text
CIRCUIT_BREAKER_FAILURE_THRESHOLD=1
CIRCUIT_BREAKER_RECOVERY_SECONDS=5
CIRCUIT_BREAKER_HALF_OPEN_MAX_PROBES=1
CIRCUIT_BREAKER_PROBE_LEASE_SECONDS=30
GATEWAY_HEALTH_INTERVAL_SECONDS=2
GATEWAY_MAX_ATTEMPTS=2
REQUEST_EVENT_CLAIM_IDLE_MS=2000
```

In a PowerShell window at the repository root, start two mock backends:

```powershell
$env:INSTANCE_NAME = "mock-1"
$backend1 = Start-Process -PassThru `
  -FilePath ".\.venv\Scripts\python.exe" `
  -ArgumentList @("-m", "uvicorn", "sample_services.mock_service:app", "--host", "127.0.0.1", "--port", "8001") `
  -RedirectStandardOutput "$PWD\backend-8001.log" `
  -RedirectStandardError "$PWD\backend-8001-error.log"

$env:INSTANCE_NAME = "mock-2"
$backend2 = Start-Process -PassThru `
  -FilePath ".\.venv\Scripts\python.exe" `
  -ArgumentList @("-m", "uvicorn", "sample_services.mock_service:app", "--host", "127.0.0.1", "--port", "8002") `
  -RedirectStandardOutput "$PWD\backend-8002.log" `
  -RedirectStandardError "$PWD\backend-8002-error.log"
```

Start the worker in another PowerShell window and keep its PID:

```powershell
$worker = Start-Process -PassThru `
  -FilePath ".\.venv\Scripts\python.exe" `
  -ArgumentList @("-m", "app.workers.request_event_worker") `
  -RedirectStandardOutput "$PWD\request-worker.log" `
  -RedirectStandardError "$PWD\request-worker-error.log"
```

In a traffic window, set the API key and create a unique request-ID prefix:

```powershell
$env:API_SENTINEL_API_KEY = "<complete-api-key>"
$serviceSlug = "<registered-service-slug>"
$runId = [guid]::NewGuid().ToString("N")
$headers = @{ "X-API-Key" = $env:API_SENTINEL_API_KEY }
$gatewayUrl = "http://127.0.0.1:8000/gateway/$serviceSlug/products"
```

Stop only the first mock process and send traffic. The gateway log should show the `closed -> open` transition and retries should prefer the surviving instance:

```powershell
Stop-Process -Id $backend1.Id
for ($i = 1; $i -le 8; $i++) {
  $headers["X-Correlation-ID"] = "part5-$runId-$i"
  try {
    $response = Invoke-WebRequest -UseBasicParsing -Uri $gatewayUrl -Headers $headers
    Write-Host "$i status=$($response.StatusCode) cache=$($response.Headers['X-Cache'])"
  } catch {
    Write-Host "$i gateway failure"
  }
}
```

Restart the first backend, wait for at least one health-check interval and the configured recovery interval, then send more requests. The gateway log should show `open -> half_open` followed by `half_open -> closed` after a successful probe:

```powershell
$env:INSTANCE_NAME = "mock-1"
$backend1 = Start-Process -PassThru `
  -FilePath ".\.venv\Scripts\python.exe" `
  -ArgumentList @("-m", "uvicorn", "sample_services.mock_service:app", "--host", "127.0.0.1", "--port", "8001") `
  -RedirectStandardOutput "$PWD\backend-8001.log" `
  -RedirectStandardError "$PWD\backend-8001-error.log"
Start-Sleep -Seconds 7
for ($i = 9; $i -le 12; $i++) {
  $headers["X-Correlation-ID"] = "part5-$runId-$i"
  Invoke-WebRequest -UseBasicParsing -Uri $gatewayUrl -Headers $headers
}
```

To exercise pending-message recovery, stop the worker, send a second burst with a separate prefix, wait longer than `REQUEST_EVENT_CLAIM_IDLE_MS`, then restart the worker. It should reclaim pending messages and acknowledge only after inserting the batch:

```powershell
Stop-Process -Id $worker.Id
$workerRunId = [guid]::NewGuid().ToString("N")
for ($i = 1; $i -le 8; $i++) {
  $headers["X-Correlation-ID"] = "part5-$workerRunId-$i"
  Invoke-WebRequest -UseBasicParsing -Uri $gatewayUrl -Headers $headers
}
Start-Sleep -Seconds 3
$worker = Start-Process -PassThru `
  -FilePath ".\.venv\Scripts\python.exe" `
  -ArgumentList @("-m", "app.workers.request_event_worker") `
  -RedirectStandardOutput "$PWD\request-worker.log" `
  -RedirectStandardError "$PWD\request-worker-error.log"
Start-Sleep -Seconds 5
```

Check queue counters with the authenticated endpoint, then compare total and distinct event IDs for the second request prefix:

```powershell
$env:API_SENTINEL_JWT = "<user-access-token>"
Invoke-RestMethod -Headers @{ Authorization = "Bearer $env:API_SENTINEL_JWT" } `
  http://127.0.0.1:8000/api/v1/analytics/queue

docker compose exec -T postgres psql -U apisentinel -d apisentinel -c `
  "SELECT COUNT(*) AS rows, COUNT(DISTINCT event_id) AS unique_events FROM request_events WHERE request_id LIKE 'part5-$workerRunId-%';"
```

The row count should match the gateway requests actually completed for that prefix; `rows` and `unique_events` should be equal. No benchmark or runtime result is implied by these instructions.

## 9. Interview questions

### Why use a circuit breaker in addition to retries?

Retries can help a transient failure, but repeated attempts against a persistently unhealthy instance waste time and capacity. The breaker temporarily stops those attempts and admits a limited number of recovery probes.

### Why is half-open probe admission atomic?

Several gateway processes may observe the same recovery interval at once. A Redis Lua script admits only the configured number of concurrent probes and prevents each worker from independently exceeding the limit.

### Why retry only safe or explicitly idempotent requests?

A backend may have completed a mutation even when its response was lost. Repeating a non-idempotent operation can duplicate side effects. An explicit idempotency key gives the backend a stable deduplication token.

### Does a Redis Stream provide exactly-once delivery?

No. A worker can commit and crash before acknowledging, so a message can be delivered again. A unique `event_id` and conflict-safe insert make database effects idempotent.

### Why acknowledge after commit?

Acknowledging first can permanently lose an event if the database transaction later fails. Commit-first may cause redelivery, which is safe because inserts are idempotent.

### What does bounded stream retention trade away?

It limits Redis storage growth, but trimming can discard the oldest unprocessed events when producers outpace workers. Queue and pending monitoring plus capacity planning are required.

### Why keep direct-write mode?

It provides a baseline for measuring synchronous database logging against queued Redis publication. It is not the recommended mode for minimizing gateway latency.
