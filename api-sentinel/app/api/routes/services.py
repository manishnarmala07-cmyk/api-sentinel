import re
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_database_session
from app.core.dependencies import get_current_user, require_membership
from app.models.entities import HealthStatus, OrganizationRole, Service, ServiceInstance, User
from app.schemas.service import (
    ServiceCreate,
    ServiceInstanceCreate,
    ServiceInstanceResponse,
    ServiceInstanceUpdate,
    ServiceResponse,
    ServiceUpdate,
)
from app.core.response_cache import ResponseCache


router = APIRouter(prefix="/organizations/{organization_id}/services", tags=["Services"])


def service_slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "service"


@router.post("", response_model=ServiceResponse, status_code=status.HTTP_201_CREATED)
async def create_service(
    organization_id: UUID,
    payload: ServiceCreate,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    service = Service(
        organization_id=organization_id,
        name=payload.name.strip(),
        slug=service_slug(payload.slug or payload.name),
        description=payload.description,
        is_active=True,
        request_timeout_seconds=payload.request_timeout_seconds,
        cache_enabled=payload.cache_enabled,
        cache_ttl_seconds=payload.cache_ttl_seconds,
        max_cacheable_response_bytes=payload.max_cacheable_response_bytes,
    )
    session.add(service)
    try:
        await session.commit()
        await session.refresh(service)
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Service slug is already in use")
    return service


@router.get("", response_model=list[ServiceResponse])
async def list_services(
    organization_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.VIEWER, current_user, session)
    result = await session.execute(
        select(Service).where(Service.organization_id == organization_id).order_by(Service.created_at.desc())
    )
    return list(result.scalars().all())


async def get_tenant_service(session: AsyncSession, organization_id: UUID, service_id: UUID):
    result = await session.execute(
        select(Service).where(
            Service.organization_id == organization_id,
            Service.id == service_id,
        )
    )
    service = result.scalar_one_or_none()
    if service is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service not found")
    return service


@router.get("/{service_id}", response_model=ServiceResponse)
async def get_service(
    organization_id: UUID,
    service_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.VIEWER, current_user, session)
    return await get_tenant_service(session, organization_id, service_id)


@router.patch("/{service_id}", response_model=ServiceResponse)
async def update_service(
    organization_id: UUID,
    service_id: UUID,
    payload: ServiceUpdate,
    request: Request,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    service = await get_tenant_service(session, organization_id, service_id)
    updates = payload.model_dump(exclude_unset=True)
    for field, value in updates.items():
        setattr(service, field, value)
    await session.commit()
    await session.refresh(service)
    if {"cache_enabled", "cache_ttl_seconds", "max_cacheable_response_bytes"} & set(updates):
        redis_client = request.app.state.redis_client
        await ResponseCache(redis_client).invalidate_service(organization_id, service_id)
    return service


@router.delete("/{service_id}", status_code=status.HTTP_204_NO_CONTENT)
async def deactivate_service(
    organization_id: UUID,
    service_id: UUID,
    request: Request,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    service = await get_tenant_service(session, organization_id, service_id)
    service.is_active = False
    await session.commit()
    redis_client = request.app.state.redis_client
    await ResponseCache(redis_client).invalidate_service(organization_id, service_id)


@router.post("/{service_id}/cache/invalidate", status_code=status.HTTP_204_NO_CONTENT)
async def invalidate_service_cache(
    organization_id: UUID,
    service_id: UUID,
    request: Request,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    await get_tenant_service(session, organization_id, service_id)
    await ResponseCache(request.app.state.redis_client).invalidate_service(organization_id, service_id)


@router.post("/{service_id}/instances", response_model=ServiceInstanceResponse, status_code=status.HTTP_201_CREATED)
async def create_instance(
    organization_id: UUID,
    service_id: UUID,
    payload: ServiceInstanceCreate,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    await get_tenant_service(session, organization_id, service_id)
    instance = ServiceInstance(
        service_id=service_id,
        instance_name=payload.instance_name,
        base_url=payload.base_url,
        is_active=True,
        health_status=HealthStatus.UNKNOWN,
        health_check_path=payload.health_check_path,
    )
    session.add(instance)
    await session.commit()
    await session.refresh(instance)
    return instance


@router.get("/{service_id}/instances", response_model=list[ServiceInstanceResponse])
async def list_instances(
    organization_id: UUID,
    service_id: UUID,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.VIEWER, current_user, session)
    await get_tenant_service(session, organization_id, service_id)
    result = await session.execute(
        select(ServiceInstance).where(ServiceInstance.service_id == service_id)
    )
    return list(result.scalars().all())


@router.patch("/{service_id}/instances/{instance_id}", response_model=ServiceInstanceResponse)
async def update_instance(
    organization_id: UUID,
    service_id: UUID,
    instance_id: UUID,
    payload: ServiceInstanceUpdate,
    session: AsyncSession = Depends(get_database_session),
    current_user: User = Depends(get_current_user),
):
    await require_membership(organization_id, OrganizationRole.ADMIN, current_user, session)
    await get_tenant_service(session, organization_id, service_id)
    result = await session.execute(
        select(ServiceInstance).where(
            ServiceInstance.service_id == service_id,
            ServiceInstance.id == instance_id,
        )
    )
    instance = result.scalar_one_or_none()
    if instance is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service instance not found")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(instance, field, value)
    await session.commit()
    await session.refresh(instance)
    return instance
