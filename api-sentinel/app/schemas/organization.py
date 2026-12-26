from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from app.models.entities import OrganizationRole


class OrganizationCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    slug: str | None = Field(default=None, min_length=2, max_length=200)


class OrganizationResponse(BaseModel):
    id: UUID
    name: str
    slug: str
    created_at: datetime

    model_config = {"from_attributes": True}


class MemberCreate(BaseModel):
    email: EmailStr
    role: OrganizationRole = OrganizationRole.VIEWER


class MemberUpdate(BaseModel):
    role: OrganizationRole


class MemberResponse(BaseModel):
    id: UUID
    user_id: UUID
    organization_id: UUID
    role: OrganizationRole
    created_at: datetime

    model_config = {"from_attributes": True}
