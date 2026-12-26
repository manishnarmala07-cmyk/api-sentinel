import httpx

from app.core.config import get_settings


def create_http_client() -> httpx.AsyncClient:
    settings = get_settings()
    limits = httpx.Limits(
        max_connections=100,
        max_keepalive_connections=40,
        keepalive_expiry=20,
    )
    timeout = httpx.Timeout(
        settings.gateway_read_timeout_seconds,
        connect=settings.gateway_connect_timeout_seconds,
    )
    return httpx.AsyncClient(
        limits=limits,
        timeout=timeout,
        follow_redirects=False,
    )
