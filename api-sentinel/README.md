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
