# API Sentinel

API Sentinel is a Python-focused API gateway and traffic analytics project built with FastAPI.

## Prerequisites

- Python 3.11 or newer
- Docker Desktop (optional, recommended for PostgreSQL and Redis)

## Setup

```powershell
cd api-sentinel
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

## Start infrastructure

```powershell
docker compose up -d postgres redis
```

If Docker is unavailable, configure `DATABASE_URL` and `REDIS_URL` in `.env` for accessible PostgreSQL and Redis services.

## Run the application

```powershell
uvicorn app.main:app --reload
```

- Swagger: http://127.0.0.1:8000/docs
- Health: http://127.0.0.1:8000/api/v1/health
- Ready: http://127.0.0.1:8000/api/v1/health/ready

## Run the mock backend

```powershell
$env:INSTANCE_NAME="mock-service-1"
uvicorn sample_services.mock_service:app --port 8001 --reload
```

## Run tests

```powershell
pytest -q
```

## Part 2 setup

Configure the JWT variables in `.env`:

```text
JWT_SECRET_KEY=<long-random-secret>
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=60
```

Generate a local secret with Python:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

Apply database migrations:

```powershell
alembic upgrade head
```

Inspect migration status:

```powershell
alembic current
alembic history
alembic downgrade -1
alembic upgrade head
```

Part 2 provides:

- User registration and login
- Argon2 password hashing
- JWT access tokens
- Organization and membership management
- Owner, Admin, and Viewer role checks
- Secure API key creation and revocation
- Backend service and instance registration
- Backend destination URL validation
- Database-backed rate-limit policy configuration

API forwarding, runtime rate limiting, caching, load balancing, analytics, and circuit breakers are not implemented in Part 2.

## Part 3 gateway

Configure gateway and health settings in `.env`:

```text
GATEWAY_CONNECT_TIMEOUT_SECONDS=2
GATEWAY_READ_TIMEOUT_SECONDS=30
GATEWAY_MAX_REQUEST_BYTES=10485760
GATEWAY_MAX_RESPONSE_BYTES=10485760
GATEWAY_HEALTH_INTERVAL_SECONDS=30
GATEWAY_HEALTH_TIMEOUT_SECONDS=2
```

Part 3 provides:

- API-key-authenticated reverse proxy routing
- Tenant-isolated service resolution
- Shared round-robin counters through Redis
- In-memory round-robin fallback
- Reusable HTTPX AsyncClient connection pooling
- Local and public destination validation
- Periodic backend health checks
- Gateway status and timeout handling
- Correlation and routing metadata logging

Gateway format:

```text
/gateway/{service_slug}/{path}
```

Example:

```powershell
curl.exe -H "X-API-Key: <complete-api-key>" `
  http://127.0.0.1:8000/gateway/product-service/products
```

Run all three mock backends:

```powershell
$env:INSTANCE_NAME="mock-service-1"
uvicorn sample_services.mock_service:app --port 8001

$env:INSTANCE_NAME="mock-service-2"
uvicorn sample_services.mock_service:app --port 8002

$env:INSTANCE_NAME="mock-service-3"
uvicorn sample_services.mock_service:app --port 8003
```

Send 30 gateway requests:

```powershell
$env:API_SENTINEL_API_KEY="<complete-api-key>"
python scripts/gateway_demo.py --organization-slug product-service --requests 30
```

Part 3 does not implement runtime rate limiting, caching, retries, circuit breakers, or analytics ingestion.

## Part 4 traffic control

Part 4 adds:

- Epoch-aligned fixed window, exact sliding window, and token bucket Redis rate limiting
- Service-specific policies that take precedence over organization defaults
- HTTP `429` responses with `Retry-After` and rate-limit headers
- Configurable fail-closed (default) or fail-open rate-limit behavior when Redis is unavailable
- Tenant-isolated GET response caching
- Configurable service cache TTL and maximum body size
- Cache namespace invalidation on demand and after service updates/writes
- `X-Cache: HIT`, `MISS`, or `BYPASS`

Rate limiting and caching require Redis. When Redis is unavailable, rate-limit checks return HTTP `503` by default. Set `REDIS_RATE_LIMIT_FAILURE_STRATEGY=fail_open` to allow requests through with `X-RateLimit-Status: unavailable`; this is an availability-versus-enforcement trade-off.

### Demonstrations

Run one demonstration for each rate-limit algorithm. The scripts use unique IDs so each run starts with isolated quota state:

```powershell
python -m scripts.part4_rate_limit_demo --algorithm fixed_window --capacity 5 --window-seconds 10 --requests 7
python -m scripts.part4_rate_limit_demo --algorithm sliding_window --capacity 5 --window-seconds 10 --requests 7
python -m scripts.part4_rate_limit_demo --algorithm token_bucket --capacity 5 --window-seconds 10 --refill-rate 5 --requests 7
```

Add `--wait-after-reject` to wait for one rejected request's retry interval and show the next decision.

With the API and mock backend running, set the complete API key and demonstrate a cache miss followed by hits:

```powershell
$env:API_SENTINEL_API_KEY="<complete-api-key>"
python scripts/part4_cache_demo.py --requests 3
```

The cache demo can also accept `--invalidate-url <service-cache-invalidation-endpoint>` and `API_SENTINEL_JWT` to demonstrate an authorized invalidation and the next miss.

Service cache fields:

```json
{
  "cache_enabled": true,
  "cache_ttl_seconds": 60,
  "max_cacheable_response_bytes": 1048576
}
```

Run the preliminary benchmark against the same gateway endpoint:

```powershell
python scripts/part4_benchmark.py --api-key "<complete-api-key>" --requests 30
```

An actual local benchmark report is available in [docs/PART_4_BENCHMARK.md](docs/PART_4_BENCHMARK.md).

## Part 5 fault tolerance and asynchronous events

Part 5 adds:

- Per-instance Redis circuit breakers with atomic closed/open/half-open transitions
- Bounded retries for safe requests, or other methods carrying `Idempotency-Key`
- Exponential backoff with jitter, a total attempt limit, and a retry time budget
- One redacted request event per `/gateway/*` request, including cache hits, quota rejections, and gateway errors
- Redis Streams consumer-group processing into PostgreSQL `request_events`
- Idempotent batch inserts, pending-message recovery, and dead-lettering
- Authenticated queue statistics at `GET /api/v1/analytics/queue`
- A switch between queued analytics (default) and synchronous direct writes

Apply the new additive database migration before starting the gateway or worker:

```powershell
alembic upgrade head
alembic current
```

Start the request-event worker in a separate PowerShell window:

```powershell
python -m app.workers.request_event_worker
```

`REQUEST_EVENT_MODE=queued` writes to a bounded Redis Stream; the worker commits batches to PostgreSQL before acknowledging messages. `REQUEST_EVENT_MODE=direct` writes rows synchronously from the gateway and is intended for comparing request-path cost. Direct-write failures are logged and do not change the gateway response.

Circuit breaker and retry controls are environment variables; see [.env.example](.env.example). Retries use at most `GATEWAY_MAX_ATTEMPTS` total attempts within `GATEWAY_RETRY_TIME_BUDGET_SECONDS`. `GET`, `HEAD`, and `OPTIONS` are retryable by default; other methods require an `Idempotency-Key`. Internal attempts do not consume additional client rate-limit quota.

Request events exclude request headers, bodies, and query strings. Endpoints use the route template, and error categories come from a fixed set so credentials and sensitive query values are not copied into analytics records.

Queue size, consumer-group pending count, and dead-letter count are available to authenticated users:

```powershell
$env:API_SENTINEL_JWT="<user-access-token>"
Invoke-RestMethod -Headers @{ Authorization = "Bearer $env:API_SENTINEL_JWT" } `
  http://127.0.0.1:8000/api/v1/analytics/queue
```

See [docs/PART_5_REVISION.md](docs/PART_5_REVISION.md) for delivery semantics, trade-offs, tests, and the backend/worker recovery demonstration.
