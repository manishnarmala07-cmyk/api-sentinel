import re
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_database_session
from app.core.dependencies import get_current_user, require_membership
from app.models.entities import Membership, Organization, OrganizationRole, User
from app.schemas.organization import (
    MemberCreate,
    MemberResponse,
    MemberUpdate,
    OrganizationCreate,
    OrganizationResponse,
)


router = APIRouter(prefix="/organizations", tags=["Organizations"])


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "organization"


@router.post("", response_model=OrganizationResponse, status_code=status.HTTP_201_CREATED)
async def create_organization(
    payload: OrganizationCreate,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    organization = Organization(name=payload.name.strip(), slug=slugify(payload.slug or payload.name))
    session.add(organization)
    try:
        await session.flush()
        session.add(
            Membership(
                user_id=current_user.id,
                organization_id=organization.id,
                role=OrganizationRole.OWNER,
            )
        )
        await session.commit()
        await session.refresh(organization)
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Organization slug is already in use")
    return organization


@router.get("", response_model=list[OrganizationResponse])
async def list_organizations(
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    result = await session.execute(
        select(Organization)
        .join(Membership, Membership.organization_id == Organization.id)
        .where(Membership.user_id == current_user.id)
        .order_by(Organization.created_at.desc())
    )
    return list(result.scalars().all())


@router.get("/{organization_id}", response_model=OrganizationResponse)
async def get_organization(
    organization_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.VIEWER, current_user, session)
    result = await session.execute(select(Organization).where(Organization.id == organization_id))
    return result.scalar_one_or_none() or raise_not_found()


def raise_not_found():
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")


@router.post("/{organization_id}/members", response_model=MemberResponse, status_code=status.HTTP_201_CREATED)
async def add_member(
    organization_id: UUID,
    payload: MemberCreate,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    result = await session.execute(select(User).where(User.email == str(payload.email).lower()))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if payload.role == OrganizationRole.OWNER:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Owner role cannot be assigned to an existing member")

    membership = Membership(user_id=user.id, organization_id=organization_id, role=payload.role)
    session.add(membership)
    try:
        await session.commit()
        await session.refresh(membership)
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Membership already exists")
    return membership


@router.get("/{organization_id}/members", response_model=list[MemberResponse])
async def list_members(
    organization_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.VIEWER, current_user, session)
    result = await session.execute(select(Membership).where(Membership.organization_id == organization_id))
    return list(result.scalars().all())


@router.patch("/{organization_id}/members/{user_id}", response_model=MemberResponse)
async def update_member(
    organization_id: UUID,
    user_id: UUID,
    payload: MemberUpdate,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    acting = await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    result = await session.execute(
        select(Membership).where(
            Membership.organization_id == organization_id,
            Membership.user_id == user_id,
        )
    )
    membership = result.scalar_one_or_none()
    if membership is None:
        raise_not_found()
    if payload.role == OrganizationRole.OWNER and acting.role != OrganizationRole.OWNER:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only an owner can assign the owner role")
    membership.role = payload.role
    await session.commit()
    await session.refresh(membership)
    return membership


@router.delete("/{organization_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    organization_id: UUID,
    user_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    acting = await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    result = await session.execute(
        select(Membership).where(
            Membership.organization_id == organization_id,
            Membership.user_id == user_id,
        )
    )
    membership = result.scalar_one_or_none()
    if membership is None:
        raise_not_found()
    if membership.role == OrganizationRole.OWNER:
        owners = await session.execute(
            select(Membership).where(
                Membership.organization_id == organization_id,
                Membership.role == OrganizationRole.OWNER,
            )
        )
        if len(list(owners.scalars().all())) <= 1:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The final organization owner cannot be removed")
    await session.delete(membership)
    await session.commit()
