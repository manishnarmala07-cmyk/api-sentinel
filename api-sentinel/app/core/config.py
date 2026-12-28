from functools import lru_cache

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

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        populate_by_name=True,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
