# API Sentinel - Part 1 Interview Revision

## 1. Part 1 Overview

Part 1 establishes the backend foundation for API Sentinel. It does not include authentication, rate limiting, caching, routing, analytics, or load balancing.

The completed foundation provides:

- A Python 3.13 FastAPI application
- Modular application folders
- Pydantic Settings-based configuration
- Structured JSON-style logging
- Asynchronous SQLAlchemy and PostgreSQL support
- Asynchronous Redis support
- Liveness and readiness endpoints
- Request correlation IDs
- Global exception handling
- A separate mock backend service
- Docker Compose definitions for PostgreSQL and Redis
- Automated foundational tests

## 2. Important APIs

| Method | Endpoint | Purpose | External dependencies |
|---|---|---|---|
| `GET` | `/` | Application name, description, version, and environment | No |
| `GET` | `/api/v1/health` | Process liveness check | No |
| `GET` | `/api/v1/health/ready` | PostgreSQL and Redis readiness check | Yes |
| `GET` | `/api/v1/info` | API and application metadata | No |
| `GET` | `/docs` | Swagger UI documentation | No |
| `GET` | `/redoc` | ReDoc documentation | No |

Mock backend endpoints:

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | Mock instance health |
| `GET` | `/products` | Product list |
| `GET` | `/products/{product_id}` | Individual product |
| `GET` | `/slow` | Delayed response for timeout testing |
| `GET` | `/error` | Simulated HTTP 500 response |

### Root response

```json
{
  "name": "API Sentinel",
  "description": "Intelligent API traffic management and analytics platform.",
  "version": "0.1.0",
  "environment": "development"
}
```

### Liveness response

```json
{
  "status": "alive"
}
```

### Readiness response

```json
{
  "status": "ready",
  "components": {
    "database": "healthy",
    "redis": "healthy"
  }
}
```

When a dependency is unavailable:

```json
{
  "status": "unavailable",
  "components": {
    "database": "healthy",
    "redis": "unhealthy"
  }
}
```

The readiness endpoint returns HTTP `503 Service Unavailable` when any required dependency is unhealthy.

## 3. Folder Structure

```text
api-sentinel/
├── app/
│   ├── main.py                    # Application creation and lifespan
│   ├── api/routes/health.py       # Health, readiness, and info routes
│   └── core/
│       ├── config.py              # Environment configuration
│       ├── database.py            # SQLAlchemy async engine/session
│       ├── redis.py               # Redis client and health check
│       └── logging.py             # Structured logging setup
├── sample_services/mock_service.py
├── tests/test_health.py
├── docker-compose.yml
├── requirements.txt
├── requirements-dev.txt
├── .env.example
└── README.md
```

## 4. Important Concepts

### FastAPI

FastAPI is an asynchronous Python web framework based on Starlette and Pydantic.

It was selected because it provides:

- Native `async` support
- Automatic OpenAPI and Swagger documentation
- Pydantic request and response validation
- Dependency injection
- High-performance ASGI routing
- Lightweight HTTP exception handling

### ASGI and Uvicorn

ASGI is the asynchronous server interface used by FastAPI. Uvicorn is an ASGI server that accepts network connections and executes the application.

Unlike synchronous WSGI applications, ASGI supports asynchronous request and WebSocket processing.

### Lifespan management

The lifespan context manager initializes shared resources when the application starts and releases them during shutdown.

In this project, lifespan:

1. Creates the SQLAlchemy engine.
2. Creates the Redis client.
3. Stores resources on `app.state`.
4. Closes Redis during shutdown.
5. Disposes the SQLAlchemy engine during shutdown.

For interview revision:

> Lifespan management is used for application-wide resources that should be initialized once and cleaned up safely.

### Pydantic Settings

`BaseSettings` reads configuration from environment variables and a local `.env` file.

Benefits include:

- Centralized configuration
- Type conversion
- Validation
- Sensible defaults
- Separate environment-specific behavior

### Database connectivity

SQLAlchemy provides SQL abstraction and connection pooling. `asyncpg` provides the PostgreSQL asynchronous driver.

Important components:

- `create_async_engine()` creates the engine and pool.
- `async_sessionmaker` creates asynchronous session factories.
- `pool_pre_ping=True` verifies pooled connections before use.
- `SELECT 1` verifies database connectivity.
- `engine.dispose()` closes the engine and pooled connections.

### Redis connectivity

The Redis Python client uses `Redis.from_url()` to create an asynchronous client.

The project configures:

- UTF-8 decoding
- String response decoding
- Connection timeout
- Socket timeout

`PING` verifies Redis connectivity. `aclose()` releases the Redis connection during shutdown.

### Liveness versus readiness

| Check | Question | External dependency |
|---|---|---|
| Liveness | Is the application process running? | No |
| Readiness | Can the application serve traffic? | Yes |

Liveness should not fail because PostgreSQL or Redis is temporarily unavailable. Readiness should fail with HTTP `503` if a required dependency is unavailable.

In Kubernetes-style deployments:

- A liveness failure may restart the container.
- A readiness failure removes the instance from traffic.

### Correlation ID

A correlation ID groups logs and downstream operations belonging to the same request.

Behavior:

- If `X-Correlation-ID` is supplied, the application preserves it.
- Otherwise, the application generates a UUID.
- The ID is returned in the response header.
- The ID is included in application log context.

Example:

```http
X-Correlation-ID: 49d7fe21-0d3a-4be4-89c9-5a44eb9b8a74
```

### Request logging middleware

HTTP middleware wraps every request.

The middleware:

1. Reads or creates a correlation ID.
2. Stores it on `request.state`.
3. Calls the remaining application.
4. Reads the response status.
5. Logs method, path, status, and correlation ID.
6. Adds the correlation ID to the response.

### Global exception handling

The application uses separate handlers for:

- Pydantic/FastAPI validation errors
- HTTP exceptions
- Unexpected exceptions

Unexpected exceptions return a sanitized HTTP `500` response. Internal exception details are logged instead of sent to the client.

### Connection pooling

A pool maintains reusable database connections.

Advantages:

- Avoids the cost of opening a database connection for every request.
- Limits concurrent connection consumption.
- Supports predictable resource use.

The configuration limits the pool to five permanent connections and ten overflow connections.

### Async I/O

Asynchronous functions allow the event loop to process other work while network operations wait.

Example:

```python
async def check_database():
    async with engine.connect() as connection:
        await connection.execute(text("SELECT 1"))
```

This is suitable for PostgreSQL, Redis, HTTPX, and other network I/O.

### Mock backend service

The mock service demonstrates a future gateway downstream target.

It includes:

- Normal product responses
- Configurable instance name
- Delayed response behavior
- HTTP 500 behavior
- A dedicated health endpoint

The instance name can be changed with `INSTANCE_NAME` to simulate multiple backend instances.

## 5. Configuration

Environment variables used in Part 1:

| Variable | Example |
|---|---|
| `APP_NAME` | `API Sentinel` |
| `APP_VERSION` | `0.1.0` |
| `APP_ENV` | `development` |
| `DEBUG` | `false` |
| `DATABASE_URL` | `postgresql+asyncpg://apisentinel:apisentinel@localhost:5432/apisentinel` |
| `REDIS_URL` | `redis://localhost:6379/0` |
| `LOG_LEVEL` | `INFO` |

Sensitive values belong in `.env`, which is ignored by Git. `.env.example` contains safe placeholders only.

Never expose database URLs or credentials in API responses or logs.

## 6. Docker Compose

The Compose file creates only PostgreSQL and Redis:

- PostgreSQL port: `5432`
- Redis port: `6379`
- PostgreSQL persistent volume
- Redis persistent volume
- Built-in container health checks

Start infrastructure:

```powershell
docker compose up -d postgres redis
```

Stop infrastructure:

```powershell
docker compose down
```

Docker is optional for unit testing. It is needed for live PostgreSQL and Redis verification.

## 7. Testing Strategy

Part 1 tests:

- Root endpoint
- Liveness endpoint
- Application information endpoint
- Healthy readiness
- Unhealthy readiness
- Generated correlation ID
- Preserved caller correlation ID
- Mock products and health endpoints

Readiness tests replace infrastructure checks with asynchronous functions using `monkeypatch`. This keeps tests fast and independent of Docker.

Testing principles demonstrated:

- Unit tests do not depend exclusively on external services.
- Health and mock APIs are verified with `TestClient`.
- Dependency failures are tested explicitly.
- Correlation behavior is verified through response headers.

## 8. Important Interview Questions

### What is the difference between FastAPI and a basic Python HTTP server?

A basic server only handles HTTP communication. FastAPI provides routing, validation, dependency injection, OpenAPI generation, middleware, exception handling, and asynchronous request support.

### Why use Pydantic Settings?

It centralizes environment configuration and validates types. It avoids scattering `os.getenv()` calls throughout the application and provides defaults and clear configuration models.

### Why use SQLAlchemy with asyncpg?

SQLAlchemy provides connection pooling and a consistent asynchronous SQL toolkit. `asyncpg` is an efficient PostgreSQL driver. Together, they support non-blocking database I/O.

### Is async always faster?

No. Async improves concurrency when tasks wait on network or I/O. CPU-heavy work should use separate worker processes or executors rather than blocking async handlers.

### What happens if a pooled database connection is stale?

`pool_pre_ping=True` checks the connection before handing it to the application. If the connection is invalid, SQLAlchemy replaces it with a usable connection.

### Why separate `/health` and `/health/ready`?

The process can be alive even if PostgreSQL or Redis is unavailable. Readiness determines whether the process should receive traffic. Combining both checks into liveness can cause unnecessary container restarts.

### What is a correlation ID?

A unique identifier associated with a request throughout a distributed system. It supports tracing, debugging, support investigation, and future analytics.

### Why should internal exceptions not be returned to clients?

Stack traces and infrastructure details can expose implementation or security information. The client receives a safe general error while logs contain the detailed failure.

### Why use Docker Compose only for infrastructure in Part 1?

PostgreSQL and Redis are external dependencies. Keeping the application out of Compose provides a simpler development foundation before full containerization in a later part.

### What is the difference between an engine and a session?

The engine owns connection pooling and database connectivity configuration. A session represents a unit of work used to execute operations and coordinate transactions.

### What is middleware?

Middleware intercepts requests before routing and processes responses before they leave the application. It is useful for correlation IDs, logging, security headers, and request metrics.

### What happens during application shutdown?

The lifespan context manager closes Redis and disposes of the SQLAlchemy engine. This prevents resource leaks and allows connections to close cleanly.

### Why use HTTP 503 for readiness failure?

HTTP 503 means the service is temporarily unable to handle the request. It is appropriate when an application instance cannot reach a required dependency.

## 9. Request Execution Flow

```text
Client
  |
  | HTTP request
  v
Uvicorn ASGI server
  |
  v
FastAPI application
  |
  v
Correlation middleware
  |
  v
API route
  |
  +-- /health: immediate in-process response
  |
  +-- /health/ready:
  |     ├-- SQLAlchemy SELECT 1
  |     └-- Redis PING
  |
  v
Response created
  |
  v
Correlation ID added
  |
  v
Structured log recorded
  |
  v
Client
```

## 10. Commands for Revision

Activate environment and run tests:

```powershell
cd D:\FinalProject\api-sentinel
.\.venv\Scripts\Activate.ps1
pytest -q
```

Run the API:

```powershell
uvicorn app.main:app --reload
```

Run the mock backend:

```powershell
$env:INSTANCE_NAME="mock-service-1"
uvicorn sample_services.mock_service:app --port 8001 --reload
```

Start infrastructure:

```powershell
docker compose up -d postgres redis
```

Useful URLs:

- Swagger: `http://127.0.0.1:8000/docs`
- Root: `http://127.0.0.1:8000/`
- Liveness: `http://127.0.0.1:8000/api/v1/health`
- Readiness: `http://127.0.0.1:8000/api/v1/health/ready`
- API info: `http://127.0.0.1:8000/api/v1/info`
- Mock products: `http://127.0.0.1:8001/products`

## 11. Project Status

Part 1 acceptance targets and status:

- FastAPI application starts: **Verified**
- Swagger documentation available: **Verified**
- Mock backend runs independently: **Verified**
- Unit tests pass: **Verified, 8 tests**
- PostgreSQL and Redis live connectivity: **Requires Docker Desktop**
- Folder structure ready for future parts: **Verified**
- Environment credentials separated: **Verified**
- No authentication or gateway features added: **As intended**
