from datetime import datetime, timedelta, timezone


def register_and_login(client, email="owner@example.com", name="Owner"):
    register = client.post(
        "/api/v1/auth/register",
        json={"full_name": name, "email": email, "password": "StrongPassword123!"},
    )
    assert register.status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def create_organization(client, headers, name="Acme Systems"):
    response = client.post(
        "/api/v1/organizations",
        headers=headers,
        json={"name": name},
    )
    assert response.status_code == 201
    return response.json()


def test_api_key_creation_listing_revoke_and_expiration(client):
    headers = register_and_login(client)
    organization = create_organization(client, headers)
    organization_id = organization["id"]

    created = client.post(
        f"/api/v1/organizations/{organization_id}/api-keys",
        headers=headers,
        json={"name": "Gateway Key", "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()},
    )
    assert created.status_code == 201
    body = created.json()
    assert body["full_key"].startswith("aps_")
    assert "full_key" not in str(client.get(
        f"/api/v1/organizations/{organization_id}/api-keys",
        headers=headers,
    ).json())

    revoked = client.delete(
        f"/api/v1/organizations/{organization_id}/api-keys/{body['id']}",
        headers=headers,
    )
    assert revoked.status_code == 204


def test_service_instance_validation_and_registry(client):
    headers = register_and_login(client)
    organization = create_organization(client, headers)
    organization_id = organization["id"]

    created = client.post(
        f"/api/v1/organizations/{organization_id}/services",
        headers=headers,
        json={
            "name": "Product Service",
            "slug": "product-service",
            "description": "Product catalog",
            "request_timeout_seconds": 15,
        },
    )
    assert created.status_code == 201
    service_id = created.json()["id"]

    instance = client.post(
        f"/api/v1/organizations/{organization_id}/services/{service_id}/instances",
        headers=headers,
        json={"instance_name": "product-1", "base_url": "http://127.0.0.1:8001"},
    )
    assert instance.status_code == 201

    private_url = client.post(
        f"/api/v1/organizations/{organization_id}/services/{service_id}/instances",
        headers=headers,
        json={"instance_name": "private", "base_url": "http://10.0.0.5"},
    )
    assert private_url.status_code == 422


def test_rate_limit_policy_validation_and_conflict(client):
    headers = register_and_login(client)
    organization = create_organization(client, headers)
    organization_id = organization["id"]

    invalid = client.post(
        f"/api/v1/organizations/{organization_id}/rate-limit-policies",
        headers=headers,
        json={
            "name": "Invalid Bucket",
            "algorithm": "token_bucket",
            "capacity": 100,
            "time_window_seconds": 60,
        },
    )
    assert invalid.status_code == 422

    payload = {
        "name": "Organization Bucket",
        "algorithm": "token_bucket",
        "capacity": 100,
        "time_window_seconds": 60,
        "refill_rate": 10,
        "is_active": True,
    }
    first = client.post(
        f"/api/v1/organizations/{organization_id}/rate-limit-policies",
        headers=headers,
        json=payload,
    )
    assert first.status_code == 201

    conflict = client.post(
        f"/api/v1/organizations/{organization_id}/rate-limit-policies",
        headers=headers,
        json={**payload, "name": "Conflict Bucket"},
    )
    assert conflict.status_code == 409
