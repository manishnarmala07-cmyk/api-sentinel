import asyncio
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.core.destination_security import LOCAL_DESTINATIONS, validate_destination
from app.core.gateway_routing import fallback_counters, next_round_robin_index
from app.models.entities import HealthStatus, ServiceInstance


def register_login_and_org(client, suffix="gateway"):
    email = f"{suffix}@example.com"
    password = "StrongPassword123!"
    assert client.post(
        "/api/v1/auth/register",
        json={"full_name": "Gateway Owner", "email": email, "password": password},
    ).status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    organization = client.post(
        "/api/v1/organizations",
        headers=headers,
        json={"name": "Gateway Company", "slug": f"{suffix}-company"},
    )
    assert organization.status_code == 201
    return headers, organization.json()


def test_gateway_missing_and_invalid_api_key(client):
    missing = client.get("/gateway/product-service/products")
    assert missing.status_code == 401

    invalid = client.get(
        "/gateway/product-service/products",
        headers={"X-API-Key": "aps_invalid_secret"},
    )
    assert invalid.status_code == 401


@pytest.mark.asyncio
async def test_round_robin_is_separate_and_concurrent():
    organization_id = uuid4()
    service_a = uuid4()
    service_b = uuid4()
    indexes_a = [
        await next_round_robin_index(None, organization_id, service_a, 3)
        for _ in range(6)
    ]
    indexes_b = [
        await next_round_robin_index(None, organization_id, service_b, 3)
        for _ in range(3)
    ]
    assert indexes_a == [0, 1, 2, 0, 1, 2]
    assert indexes_b == [0, 1, 2]

    concurrent_service = uuid4()
    concurrent = await asyncio.gather(*[
        next_round_robin_index(None, organization_id, concurrent_service, 2)
        for _ in range(20)
    ])
    assert set(concurrent) == {0, 1}


def test_gateway_forwarding_with_mock_transport(client, test_engine):
    headers, organization = register_login_and_org(client)
    organization_id = organization["id"]

    key_response = client.post(
        f"/api/v1/organizations/{organization_id}/api-keys",
        headers=headers,
        json={"name": "Gateway Test Key"},
    )
    assert key_response.status_code == 201
    api_key = key_response.json()["full_key"]

    service_response = client.post(
        f"/api/v1/organizations/{organization_id}/services",
        headers=headers,
        json={"name": "Product Service", "slug": "product-service", "request_timeout_seconds": 10},
    )
    assert service_response.status_code == 201
    service_id = service_response.json()["id"]

    instance_response = client.post(
        f"/api/v1/organizations/{organization_id}/services/{service_id}/instances",
        headers=headers,
        json={
            "instance_name": "mock-1",
            "base_url": "http://127.0.0.1:8001",
            "health_check_path": "/health",
        },
    )
    assert instance_response.status_code == 201
    instance_id = instance_response.json()["id"]

    async def mark_healthy():
        async with test_engine.begin() as connection:
            from sqlalchemy import update
            from uuid import UUID
            await connection.execute(
                update(ServiceInstance)
                .where(ServiceInstance.id == UUID(instance_id))
                .values(health_status=HealthStatus.HEALTHY)
            )

    asyncio.run(mark_healthy())

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/products"
        assert request.url.params["category"] == "tools"
        assert "X-API-Key" not in request.headers
        assert "Authorization" not in request.headers
        assert request.headers["X-Correlation-ID"] == "gateway-test-id"
        return httpx.Response(
            201,
            headers={
                "Content-Type": "application/json",
                "X-Backend-Instance": "mock-1",
            },
            json={"instance": "mock-1", "ok": True},
        )

    from app.main import app
    original = getattr(app.state, "http_client", None)
    app.state.http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    )
    try:
        response = client.post(
            "/gateway/product-service/products?category=tools",
            headers={
                "X-API-Key": api_key,
                "X-Correlation-ID": "gateway-test-id",
                "Authorization": "Bearer secret",
                "Content-Type": "application/json",
            },
            json={"name": "Mouse"},
        )
        assert response.status_code == 201
        assert response.headers["X-Correlation-ID"] == "gateway-test-id"
        assert response.headers["X-Backend-Instance"] == "mock-1"
        assert response.json()["ok"] is True
    finally:
        asyncio.run(app.state.http_client.aclose())
        app.state.http_client = original


@pytest.mark.asyncio
async def test_local_destination_allowlist_and_disallowed_destinations():
    assert "http://127.0.0.1:8001" in LOCAL_DESTINATIONS
    assert await validate_destination("http://127.0.0.1:8001") == "http://127.0.0.1:8001"
    with pytest.raises(ValueError):
        await validate_destination("http://127.0.0.1:9999")
    with pytest.raises(ValueError):
        await validate_destination("ftp://127.0.0.1:8001")
