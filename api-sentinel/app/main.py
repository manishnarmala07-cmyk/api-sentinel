from contextlib import asynccontextmanager
import time
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes.health import router as health_router
from app.api.routes.auth import router as auth_router
from app.api.routes.organizations import router as organizations_router
from app.api.routes.api_keys import router as api_keys_router
from app.api.routes.services import router as services_router
from app.api.routes.rate_limit_policies import router as rate_limit_policies_router
from app.core.config import get_settings
from app.core.database import close_database, get_database_engine
from app.core.logging import configure_logging, get_logger
from app.core.redis import close_redis, get_redis_client
from app.core.http_client import create_http_client
from app.core.health_monitor import HealthMonitor
from app.core.database import get_session_factory
from app.core.request_events import build_request_event, publish_request_event
from app.api.routes.gateway import router as gateway_router
from app.api.routes.analytics import router as analytics_router


settings = get_settings()
configure_logging(settings.log_level)
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.database_engine = get_database_engine()
    app.state.redis_client = get_redis_client()
    app.state.http_client = create_http_client()
    app.state.health_monitor = HealthMonitor(
        session_factory=get_session_factory(),
        http_client=app.state.http_client,
        interval_seconds=settings.gateway_health_interval_seconds,
    )
    app.state.analytics_session_factory = get_session_factory()
    app.state.request_event_mode = settings.request_event_mode
    app.state.health_monitor.start()
    logger.info("Application startup", extra={"app_name": settings.app_name})
    yield
    await app.state.health_monitor.stop()
    await app.state.http_client.aclose()
    await close_redis(app.state.redis_client)
    await close_database(app.state.database_engine)
    logger.info("Application shutdown", extra={"app_name": settings.app_name})


app = FastAPI(
    title=settings.app_name,
    description="Intelligent API traffic management and analytics platform.",
    version=settings.app_version,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    correlation_id = request.headers.get("X-Correlation-ID") or str(uuid4())
    request.state.correlation_id = correlation_id
    request.state.started_at = time.monotonic()
    request.state.retry_count = 0
    request.state.upstream_latency_ms = None
    request.state.rate_limited = False

    async def publish_event(status_code: int, cache_hit: bool = False) -> None:
        if not request.url.path.startswith("/gateway/"):
            return
        event = build_request_event(request, status_code, cache_hit=cache_hit)
        try:
            await publish_request_event(
                event,
                mode=getattr(
                    request.app.state,
                    "request_event_mode",
                    settings.request_event_mode,
                ),
                redis=getattr(request.app.state, "redis_client", None),
                session_factory=getattr(
                    request.app.state,
                    "analytics_session_factory",
                    get_session_factory(),
                ),
                stream_maxlen=settings.request_event_stream_maxlen,
            )
        except Exception:
            logger.exception(
                "Request event publication failed",
                extra={
                    "correlation_id": correlation_id,
                    "error_category": "request_event_publish_failed",
                },
            )

    try:
        response = await call_next(request)
        await publish_event(
            response.status_code,
            cache_hit=response.headers.get("X-Cache") == "HIT",
        )
        logger.info(
            "Request completed",
            extra={
                "correlation_id": correlation_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
            },
        )
        response.headers["X-Correlation-ID"] = correlation_id
        return response
    except Exception:
        await publish_event(500)
        logger.exception(
            "Request failed",
            extra={
                "correlation_id": correlation_id,
                "method": request.method,
                "path": request.url.path,
            },
        )
        raise


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={
            "error": "validation_error",
            "detail": jsonable_encoder(exc.errors()),
            "correlation_id": getattr(request.state, "correlation_id", None),
        },
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": "http_error",
            "detail": exc.detail,
            "correlation_id": getattr(request.state, "correlation_id", None),
        },
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception(
        "Unhandled application error",
        extra={"correlation_id": getattr(request.state, "correlation_id", None)},
    )
    return JSONResponse(
        status_code=500,
        content={
            "error": "internal_server_error",
            "detail": "An unexpected error occurred.",
            "correlation_id": getattr(request.state, "correlation_id", None),
        },
    )


@app.get("/", tags=["Application"])
async def root():
    return {
        "name": settings.app_name,
        "description": app.description,
        "version": settings.app_version,
        "environment": settings.app_env,
    }


app.include_router(health_router, prefix="/api/v1", tags=["Health"])
app.include_router(auth_router, prefix="/api/v1")
app.include_router(organizations_router, prefix="/api/v1")
app.include_router(api_keys_router, prefix="/api/v1")
app.include_router(services_router, prefix="/api/v1")
app.include_router(rate_limit_policies_router, prefix="/api/v1")
app.include_router(gateway_router)
app.include_router(analytics_router, prefix="/api/v1")
