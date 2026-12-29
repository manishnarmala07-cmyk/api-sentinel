from fastapi import APIRouter, Depends, HTTPException, Request, status
from redis.exceptions import RedisError

from app.core.dependencies import get_current_user
from app.core.logging import get_logger
from app.core.request_events import request_event_queue_stats
from app.models.entities import User


router = APIRouter(prefix="/analytics", tags=["Analytics"])
logger = get_logger(__name__)


@router.get("/queue")
async def queue_stats(
    request: Request,
    current_user: User = Depends(get_current_user),
) -> dict[str, int]:
    redis_client = getattr(request.app.state, "redis_client", None)
    if redis_client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Request event queue is unavailable",
        )
    try:
        return await request_event_queue_stats(redis_client)
    except RedisError:
        logger.exception(
            "Request event queue statistics unavailable",
            extra={
                "user_id": str(current_user.id),
                "error_category": "request_event_queue_unavailable",
            },
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Request event queue is unavailable",
        )
