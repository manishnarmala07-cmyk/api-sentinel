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
    if parsed.query or parsed.fragment or (parsed.path not in {"", "/"}):
        raise ValueError("Backend URL must contain only an origin")
    settings = get_settings()
    if hostname in {"localhost", "127.0.0.1", "::1"}:
        if settings.app_env.lower() not in {"development", "test"}:
            raise ValueError("Localhost backend destinations are not allowed in public environments")
        if url.rstrip("/") not in {
            "http://127.0.0.1:8001",
            "http://127.0.0.1:8002",
            "http://127.0.0.1:8003",
        }:
            raise ValueError("Localhost destination is not in the development allowlist")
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
    cache_enabled: bool = False
    cache_ttl_seconds: int = Field(default=60, gt=0, le=86400)
    max_cacheable_response_bytes: int = Field(default=1_048_576, gt=0, le=10_485_760)


class ServiceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    request_timeout_seconds: int | None = Field(default=None, gt=0, le=300)
    is_active: bool | None = None
    cache_enabled: bool | None = None
    cache_ttl_seconds: int | None = Field(default=None, gt=0, le=86400)
    max_cacheable_response_bytes: int | None = Field(default=None, gt=0, le=10_485_760)


class ServiceResponse(BaseModel):
    id: UUID
    organization_id: UUID
    name: str
    slug: str
    description: str | None
    is_active: bool
    request_timeout_seconds: int
    cache_enabled: bool
    cache_ttl_seconds: int
    max_cacheable_response_bytes: int
    created_at: datetime

    model_config = {"from_attributes": True}


class ServiceInstanceCreate(BaseModel):
    instance_name: str = Field(min_length=2, max_length=200)
    base_url: str = Field(min_length=1, max_length=2048)
    health_check_path: str = Field(default="/health", min_length=1, max_length=2048)

    @model_validator(mode="after")
    def approved_destination(self):
        self.base_url = validate_backend_url(self.base_url)
        return self


class ServiceInstanceUpdate(BaseModel):
    instance_name: str | None = Field(default=None, min_length=2, max_length=200)
    base_url: str | None = Field(default=None, min_length=1, max_length=2048)
    is_active: bool | None = None
    health_check_path: str | None = Field(default=None, min_length=1, max_length=2048)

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
    health_check_path: str
    last_health_check_at: datetime | None
    last_health_status_code: int | None
    health_check_latency_ms: int | None
    created_at: datetime

    model_config = {"from_attributes": True}
