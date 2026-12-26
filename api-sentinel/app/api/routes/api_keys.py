from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_database_session
from app.core.dependencies import get_current_user, require_membership
from app.core.security import generate_api_key
from app.models.entities import APIKey, OrganizationRole, User
from app.schemas.api_key import APIKeyCreate, APIKeyCreatedResponse, APIKeyResponse


router = APIRouter(prefix="/organizations/{organization_id}/api-keys", tags=["API Keys"])


@router.post("", response_model=APIKeyCreatedResponse, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    organization_id: UUID,
    payload: APIKeyCreate,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    if payload.expires_at is not None:
        expires = payload.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= datetime.now(timezone.utc):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Expiration must be in the future")
    else:
        expires = None

    full_key, prefix, key_hash = generate_api_key()
    api_key = APIKey(
        organization_id=organization_id,
        created_by_user_id=current_user.id,
        name=payload.name,
        key_prefix=prefix,
        key_hash=key_hash,
        is_active=True,
        expires_at=expires,
    )
    session.add(api_key)
    await session.commit()
    await session.refresh(api_key)
    return APIKeyCreatedResponse(
        id=api_key.id,
        name=api_key.name,
        key_prefix=api_key.key_prefix,
        full_key=full_key,
        expires_at=api_key.expires_at,
        created_at=api_key.created_at,
    )


@router.get("", response_model=list[APIKeyResponse])
async def list_api_keys(
    organization_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.VIEWER, current_user, session)
    result = await session.execute(
        select(APIKey)
        .where(APIKey.organization_id == organization_id)
        .order_by(APIKey.created_at.desc())
    )
    return list(result.scalars().all())


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(
    organization_id: UUID,
    key_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    result = await session.execute(
        select(APIKey).where(
            APIKey.organization_id == organization_id,
            APIKey.id == key_id,
        )
    )
    api_key = result.scalar_one_or_none()
    if api_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    api_key.is_active = False
    await session.commit()
