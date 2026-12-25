from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from app.core.config import get_settings
from app.core.database import check_database
from app.core.redis import check_redis


router = APIRouter()
settings = get_settings()


@router.get("/health", status_code=status.HTTP_200_OK)
async def health():
    return {"status": "alive"}


@router.get("/health/ready")
async def readiness():
    database_healthy = await check_database()
    redis_healthy = await check_redis()

    components = {
        "database": "healthy" if database_healthy else "unhealthy",
        "redis": "healthy" if redis_healthy else "unhealthy",
    }
    is_ready = database_healthy and redis_healthy

    return JSONResponse(
        status_code=status.HTTP_200_OK if is_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "ready" if is_ready else "unavailable", "components": components},
    )


@router.get("/info")
async def info():
    return {
        "api_version": "v1",
        "application": settings.app_name,
        "application_version": settings.app_version,
        "environment": settings.app_env,
        "debug": settings.debug,
    }
