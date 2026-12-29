from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = Field(default="API Sentinel", alias="APP_NAME")
    app_version: str = Field(default="0.1.0", alias="APP_VERSION")
    app_env: str = Field(default="development", alias="APP_ENV")
    debug: bool = Field(default=False, alias="DEBUG")
    database_url: str = Field(
        default="postgresql+asyncpg://apisentinel:apisentinel@localhost:5432/apisentinel",
        alias="DATABASE_URL",
    )
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    jwt_secret_key: str = Field(
        default="change-me-for-local-development-only",
        alias="JWT_SECRET_KEY",
    )
    jwt_algorithm: str = Field(default="HS256", alias="JWT_ALGORITHM")
    access_token_expire_minutes: int = Field(
        default=60,
        alias="ACCESS_TOKEN_EXPIRE_MINUTES",
    )
    gateway_connect_timeout_seconds: float = Field(default=2.0, alias="GATEWAY_CONNECT_TIMEOUT_SECONDS")
    gateway_read_timeout_seconds: float = Field(default=30.0, alias="GATEWAY_READ_TIMEOUT_SECONDS")
    gateway_max_request_bytes: int = Field(default=10_485_760, alias="GATEWAY_MAX_REQUEST_BYTES")
    gateway_max_response_bytes: int = Field(default=10_485_760, alias="GATEWAY_MAX_RESPONSE_BYTES")
    gateway_health_interval_seconds: float = Field(default=30.0, alias="GATEWAY_HEALTH_INTERVAL_SECONDS")
    gateway_health_timeout_seconds: float = Field(default=2.0, alias="GATEWAY_HEALTH_TIMEOUT_SECONDS")
    redis_rate_limit_failure_strategy: str = Field(default="fail_closed", alias="REDIS_RATE_LIMIT_FAILURE_STRATEGY")
    gateway_cache_max_response_bytes: int = Field(default=1_048_576, alias="GATEWAY_CACHE_MAX_RESPONSE_BYTES")
    circuit_breaker_enabled: bool = Field(default=True, alias="CIRCUIT_BREAKER_ENABLED")
    circuit_breaker_failure_threshold: int = Field(default=5, gt=0, alias="CIRCUIT_BREAKER_FAILURE_THRESHOLD")
    circuit_breaker_recovery_seconds: float = Field(default=30.0, gt=0, alias="CIRCUIT_BREAKER_RECOVERY_SECONDS")
    circuit_breaker_half_open_max_probes: int = Field(default=1, gt=0, alias="CIRCUIT_BREAKER_HALF_OPEN_MAX_PROBES")
    circuit_breaker_probe_lease_seconds: float = Field(default=60.0, gt=0, alias="CIRCUIT_BREAKER_PROBE_LEASE_SECONDS")
    gateway_max_attempts: int = Field(default=3, ge=1, alias="GATEWAY_MAX_ATTEMPTS")
    gateway_retry_base_delay_seconds: float = Field(default=0.1, ge=0, alias="GATEWAY_RETRY_BASE_DELAY_SECONDS")
    gateway_retry_max_delay_seconds: float = Field(default=1.0, ge=0, alias="GATEWAY_RETRY_MAX_DELAY_SECONDS")
    gateway_retry_jitter_seconds: float = Field(default=0.1, ge=0, alias="GATEWAY_RETRY_JITTER_SECONDS")
    gateway_retry_time_budget_seconds: float = Field(default=5.0, gt=0, alias="GATEWAY_RETRY_TIME_BUDGET_SECONDS")
    request_event_mode: Literal["queued", "direct"] = Field(default="queued", alias="REQUEST_EVENT_MODE")
    request_event_stream_maxlen: int = Field(default=100_000, gt=0, alias="REQUEST_EVENT_STREAM_MAXLEN")
    request_event_dead_letter_maxlen: int = Field(default=10_000, gt=0, alias="REQUEST_EVENT_DEAD_LETTER_MAXLEN")
    request_event_batch_size: int = Field(default=100, gt=0, alias="REQUEST_EVENT_BATCH_SIZE")
    request_event_block_ms: int = Field(default=1_000, gt=0, alias="REQUEST_EVENT_BLOCK_MS")
    request_event_claim_idle_ms: int = Field(default=30_000, gt=0, alias="REQUEST_EVENT_CLAIM_IDLE_MS")
    request_event_max_attempts: int = Field(default=5, gt=0, alias="REQUEST_EVENT_MAX_ATTEMPTS")

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        populate_by_name=True,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
