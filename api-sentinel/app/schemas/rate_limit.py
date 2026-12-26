from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from app.models.entities import RateLimitAlgorithm


class RateLimitPolicyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    algorithm: RateLimitAlgorithm
    capacity: int = Field(gt=0, le=1_000_000)
    time_window_seconds: int = Field(gt=0, le=86_400)
    refill_rate: int | None = Field(default=None, gt=0, le=1_000_000)
    service_id: UUID | None = None
    is_active: bool = True

    @model_validator(mode="after")
    def validate_algorithm_fields(self):
        if self.algorithm == RateLimitAlgorithm.TOKEN_BUCKET and self.refill_rate is None:
            raise ValueError("refill_rate is required for token bucket policies")
        if self.algorithm != RateLimitAlgorithm.TOKEN_BUCKET:
            self.refill_rate = None
        return self


class RateLimitPolicyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=200)
    capacity: int | None = Field(default=None, gt=0, le=1_000_000)
    time_window_seconds: int | None = Field(default=None, gt=0, le=86_400)
    refill_rate: int | None = Field(default=None, gt=0, le=1_000_000)
    is_active: bool | None = None


class RateLimitPolicyResponse(BaseModel):
    id: UUID
    organization_id: UUID
    service_id: UUID | None
    name: str
    algorithm: RateLimitAlgorithm
    capacity: int
    time_window_seconds: int
    refill_rate: int | None
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}
