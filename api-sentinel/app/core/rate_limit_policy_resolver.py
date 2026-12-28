from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import RateLimitPolicy


async def resolve_policy(
    session: AsyncSession,
    organization_id: UUID,
    service_id: UUID,
) -> RateLimitPolicy | None:
    service_result = await session.execute(
        select(RateLimitPolicy).where(
            RateLimitPolicy.organization_id == organization_id,
            RateLimitPolicy.service_id == service_id,
            RateLimitPolicy.is_active.is_(True),
        )
    )
    service_policy = service_result.scalar_one_or_none()
    if service_policy is not None:
        return service_policy

    organization_result = await session.execute(
        select(RateLimitPolicy).where(
            RateLimitPolicy.organization_id == organization_id,
            RateLimitPolicy.service_id.is_(None),
            RateLimitPolicy.is_active.is_(True),
        )
    )
    return organization_result.scalar_one_or_none()
