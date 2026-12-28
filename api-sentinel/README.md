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

- Fixed window, sliding window, and token bucket Redis rate limiting
- Service-specific policies that take precedence over organization defaults
- HTTP `429` responses with `Retry-After` and rate-limit headers
- Fail-closed Redis infrastructure behavior
- Tenant-isolated GET response caching
- Configurable service cache TTL and maximum body size
- Cache namespace invalidation
- `X-Cache: HIT`, `MISS`, or `BYPASS`

Caching and quota enforcement require Redis. If Redis is unavailable, gateway rate-limit checks fail closed with HTTP `503`.

Service cache fields:

```json
{
  "cache_enabled": true,
  "cache_ttl_seconds": 60,
  "max_cacheable_response_bytes": 1048576
}
```

Run the preliminary benchmark:

```powershell
python scripts/part4_benchmark.py --api-key "<complete-api-key>" --requests 30
```

An actual local benchmark report is available in [docs/PART_4_BENCHMARK.md](docs/PART_4_BENCHMARK.md).
