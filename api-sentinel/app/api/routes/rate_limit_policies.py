from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.services import get_tenant_service
from app.core.database import get_database_session
from app.core.dependencies import get_current_user, require_membership
from app.models.entities import OrganizationRole, RateLimitPolicy, User
from app.schemas.rate_limit import (
    RateLimitPolicyCreate,
    RateLimitPolicyResponse,
    RateLimitPolicyUpdate,
)


router = APIRouter(prefix="/organizations/{organization_id}/rate-limit-policies", tags=["Rate Limit Policies"])


@router.post("", response_model=RateLimitPolicyResponse, status_code=status.HTTP_201_CREATED)
async def create_policy(
    organization_id: UUID,
    payload: RateLimitPolicyCreate,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    if payload.service_id is not None:
        await get_tenant_service(session, organization_id, payload.service_id)

    existing = await session.execute(
        select(RateLimitPolicy).where(
            RateLimitPolicy.organization_id == organization_id,
            RateLimitPolicy.service_id == payload.service_id,
            RateLimitPolicy.is_active.is_(True),
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An active policy already exists for this organization/service scope",
        )

    policy = RateLimitPolicy(
        organization_id=organization_id,
        service_id=payload.service_id,
        name=payload.name,
        algorithm=payload.algorithm,
        capacity=payload.capacity,
        time_window_seconds=payload.time_window_seconds,
        refill_rate=payload.refill_rate,
        is_active=payload.is_active,
    )
    session.add(policy)
    await session.commit()
    await session.refresh(policy)
    return policy


@router.get("", response_model=list[RateLimitPolicyResponse])
async def list_policies(
    organization_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.VIEWER, current_user, session)
    result = await session.execute(
        select(RateLimitPolicy)
        .where(RateLimitPolicy.organization_id == organization_id)
        .order_by(RateLimitPolicy.created_at.desc())
    )
    return list(result.scalars().all())


@router.get("/{policy_id}", response_model=RateLimitPolicyResponse)
async def get_policy(
    organization_id: UUID,
    policy_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.VIEWER, current_user, session)
    result = await session.execute(
        select(RateLimitPolicy).where(
            RateLimitPolicy.organization_id == organization_id,
            RateLimitPolicy.id == policy_id,
        )
    )
    policy = result.scalar_one_or_none()
    if policy is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rate limit policy not found")
    return policy


@router.patch("/{policy_id}", response_model=RateLimitPolicyResponse)
async def update_policy(
    organization_id: UUID,
    policy_id: UUID,
    payload: RateLimitPolicyUpdate,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    result = await session.execute(
        select(RateLimitPolicy).where(
            RateLimitPolicy.organization_id == organization_id,
            RateLimitPolicy.id == policy_id,
        )
    )
    policy = result.scalar_one_or_none()
    if policy is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rate limit policy not found")

    updates = payload.model_dump(exclude_unset=True)
    if updates.get("is_active") is True:
        existing = await session.execute(
            select(RateLimitPolicy).where(
                RateLimitPolicy.organization_id == organization_id,
                RateLimitPolicy.service_id == policy.service_id,
                RateLimitPolicy.is_active.is_(True),
                RateLimitPolicy.id != policy.id,
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An active policy already exists for this organization/service scope",
            )

    for field, value in updates.items():
        setattr(policy, field, value)
    await session.commit()
    await session.refresh(policy)
    return policy


@router.delete("/{policy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def deactivate_policy(
    organization_id: UUID,
    policy_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    result = await session.execute(
        select(RateLimitPolicy).where(
            RateLimitPolicy.organization_id == organization_id,
            RateLimitPolicy.id == policy_id,
        )
    )
    policy = result.scalar_one_or_none()
    if policy is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rate limit policy not found")
    policy.is_active = False
    await session.commit()
