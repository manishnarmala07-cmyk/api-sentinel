from datetime import datetime
from enum import Enum
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SQLEnum,
    ForeignKey,
    Integer,
    Index,
    String,
    Text,
    Uuid,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDMixin, utc_now


class OrganizationRole(str, Enum):
    OWNER = "owner"
    ADMIN = "admin"
    VIEWER = "viewer"


class RateLimitAlgorithm(str, Enum):
    FIXED_WINDOW = "fixed_window"
    SLIDING_WINDOW = "sliding_window"
    TOKEN_BUCKET = "token_bucket"


class HealthStatus(str, Enum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"


class User(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "users"

    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    memberships: Mapped[list["Membership"]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )
    created_api_keys: Mapped[list["APIKey"]] = relationship(back_populates="creator")


class Organization(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "organizations"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(200), unique=True, index=True, nullable=False)

    memberships: Mapped[list["Membership"]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    api_keys: Mapped[list["APIKey"]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    services: Mapped[list["Service"]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )
    rate_limit_policies: Mapped[list["RateLimitPolicy"]] = relationship(
        back_populates="organization",
        cascade="all, delete-orphan",
    )


class Membership(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("user_id", "organization_id", name="uq_membership_user_org"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[OrganizationRole] = mapped_column(
        SQLEnum(OrganizationRole, name="organization_role", native_enum=True),
        nullable=False,
    )

    user: Mapped["User"] = relationship(back_populates="memberships")
    organization: Mapped["Organization"] = relationship(back_populates="memberships")


class APIKey(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "api_keys"

    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    created_by_user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    organization: Mapped["Organization"] = relationship(back_populates="api_keys")
    creator: Mapped["User"] = relationship(back_populates="created_api_keys")


class Service(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "services"

    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    request_timeout_seconds: Mapped[int] = mapped_column(
        Integer,
        default=30,
        nullable=False,
    )
    cache_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cache_ttl_seconds: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    max_cacheable_response_bytes: Mapped[int] = mapped_column(Integer, default=1_048_576, nullable=False)

    organization: Mapped["Organization"] = relationship(back_populates="services")
    instances: Mapped[list["ServiceInstance"]] = relationship(
        back_populates="service",
        cascade="all, delete-orphan",
    )
    rate_limit_policies: Mapped[list["RateLimitPolicy"]] = relationship(
        back_populates="service",
    )

    __table_args__ = (
        UniqueConstraint("organization_id", "slug", name="uq_service_org_slug"),
        CheckConstraint("request_timeout_seconds > 0", name="ck_service_timeout_positive"),
    )


class ServiceInstance(Base, UUIDMixin):
    __tablename__ = "service_instances"

    service_id: Mapped[UUID] = mapped_column(
        ForeignKey("services.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    instance_name: Mapped[str] = mapped_column(String(200), nullable=False)
    base_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    health_status: Mapped[HealthStatus] = mapped_column(
        SQLEnum(HealthStatus, name="health_status", native_enum=True),
        default=HealthStatus.UNKNOWN,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )
    health_check_path: Mapped[str] = mapped_column(String(2048), default="/health", nullable=False)
    last_health_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_health_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    health_check_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    service: Mapped["Service"] = relationship(back_populates="instances")


class RateLimitPolicy(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "rate_limit_policies"

    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    service_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("services.id", ondelete="CASCADE"),
        index=True,
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    algorithm: Mapped[RateLimitAlgorithm] = mapped_column(
        SQLEnum(RateLimitAlgorithm, name="rate_limit_algorithm", native_enum=True),
        nullable=False,
    )
    capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    time_window_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    refill_rate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    organization: Mapped["Organization"] = relationship(back_populates="rate_limit_policies")
    service: Mapped["Service | None"] = relationship(back_populates="rate_limit_policies")

    __table_args__ = (
        CheckConstraint("capacity > 0", name="ck_policy_capacity_positive"),
        CheckConstraint("time_window_seconds > 0", name="ck_policy_window_positive"),
        CheckConstraint("refill_rate IS NULL OR refill_rate > 0", name="ck_policy_refill_positive"),
    )


class RequestEventRecord(Base, UUIDMixin):
    __tablename__ = "request_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_request_events_event_id"),
        Index("ix_request_events_timestamp", "timestamp"),
        Index("ix_request_events_tenant_timestamp", "tenant_id", "timestamp"),
    )

    event_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    tenant_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    service_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    endpoint: Mapped[str] = mapped_column(String(512), nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    upstream_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_hit: Mapped[bool] = mapped_column(Boolean, nullable=False)
    rate_limited: Mapped[bool] = mapped_column(Boolean, nullable=False)
    instance_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False)
    error_category: Mapped[str | None] = mapped_column(String(100), nullable=True)
