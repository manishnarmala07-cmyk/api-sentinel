from datetime import datetime
from ipaddress import ip_address
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.core.config import get_settings
from app.models.entities import HealthStatus


def validate_backend_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Base URL must be an HTTP or HTTPS URL")
    if parsed.username or parsed.password:
        raise ValueError("Credentials are not allowed in backend URLs")

    hostname = parsed.hostname.lower()
    settings = get_settings()
    if hostname in {"localhost", "127.0.0.1", "::1"}:
        if settings.app_env.lower() not in {"development", "test"}:
            raise ValueError("Localhost backend destinations are not allowed in public environments")
        return url.rstrip("/")

    try:
        address = ip_address(hostname)
        if address.is_private or address.is_loopback or address.is_link_local:
            raise ValueError("Private and loopback backend destinations are not allowed")
    except ValueError:
        try:
            ip_address(hostname)
        except ValueError:
            pass
        else:
            raise
    return url.rstrip("/")


class ServiceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    slug: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    request_timeout_seconds: int = Field(default=30, gt=0, le=300)


class ServiceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    request_timeout_seconds: int | None = Field(default=None, gt=0, le=300)
    is_active: bool | None = None


class ServiceResponse(BaseModel):
    id: UUID
    organization_id: UUID
    name: str
    slug: str
    description: str | None
    is_active: bool
    request_timeout_seconds: int
    created_at: datetime

    model_config = {"from_attributes": True}


class ServiceInstanceCreate(BaseModel):
    instance_name: str = Field(min_length=2, max_length=200)
    base_url: str = Field(min_length=1, max_length=2048)

    @model_validator(mode="after")
    def approved_destination(self):
        self.base_url = validate_backend_url(self.base_url)
        return self


class ServiceInstanceUpdate(BaseModel):
    instance_name: str | None = Field(default=None, min_length=2, max_length=200)
    base_url: str | None = Field(default=None, min_length=1, max_length=2048)
    is_active: bool | None = None

    @model_validator(mode="after")
    def approved_destination(self):
        if self.base_url is not None:
            self.base_url = validate_backend_url(self.base_url)
        return self


class ServiceInstanceResponse(BaseModel):
    id: UUID
    service_id: UUID
    instance_name: str
    base_url: str
    is_active: bool
    health_status: HealthStatus
    created_at: datetime

    model_config = {"from_attributes": True}
