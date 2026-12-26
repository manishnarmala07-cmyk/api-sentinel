from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class APIKeyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    expires_at: datetime | None = None


class APIKeyCreatedResponse(BaseModel):
    id: UUID
    name: str
    key_prefix: str
    full_key: str
    expires_at: datetime | None
    created_at: datetime


class APIKeyResponse(BaseModel):
    id: UUID
    name: str
    key_prefix: str
    is_active: bool
    expires_at: datetime | None
    last_used_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}
