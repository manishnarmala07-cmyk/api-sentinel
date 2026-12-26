import asyncio
import socket
from ipaddress import ip_address
from urllib.parse import urlparse

from app.core.config import get_settings


LOCAL_DESTINATIONS = {
    "http://127.0.0.1:8001",
    "http://127.0.0.1:8002",
    "http://127.0.0.1:8003",
}


def disallowed_ip(address: str) -> bool:
    parsed = ip_address(address)
    return (
        parsed.is_private
        or parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_reserved
        or parsed.is_multicast
        or parsed.is_unspecified
    )


async def validate_destination(base_url: str) -> str:
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Unsupported backend protocol")
    if parsed.username or parsed.password:
        raise ValueError("Credentials are not allowed in backend URLs")
    if parsed.query or parsed.fragment:
        raise ValueError("Backend URL must not contain query or fragment components")
    if parsed.path not in {"", "/"}:
        raise ValueError("Backend URL must contain only an origin")
    if not parsed.hostname:
        raise ValueError("Backend hostname is required")

    settings = get_settings()
    normalized = base_url.rstrip("/")
    hostname = parsed.hostname.lower()

    if hostname in {"localhost", "127.0.0.1", "::1"}:
        if settings.app_env.lower() not in {"development", "test"}:
            raise ValueError("Localhost backend destinations are disabled")
        if normalized not in LOCAL_DESTINATIONS:
            raise ValueError("Localhost destination is not in the development allowlist")
        return normalized

    try:
        socket_address = ip_address(hostname)
        addresses = [str(socket_address)]
    except ValueError:
        loop = asyncio.get_running_loop()
        try:
            records = await loop.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        except socket.gaierror as exc:
            raise ValueError("Backend hostname could not be resolved") from exc
        addresses = sorted({str(record[4][0]) for record in records})

    if not addresses:
        raise ValueError("Backend hostname resolved to no addresses")
    if any(disallowed_ip(address) for address in addresses):
        raise ValueError("Backend hostname resolves to a disallowed network address")
    return normalized
