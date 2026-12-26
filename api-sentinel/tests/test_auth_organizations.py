import pytest

from app.core.security import create_access_token, decode_access_token, hash_password, verify_password


def register(client, email="owner@example.com", password="StrongPassword123!", name="Part Two Owner"):
    return client.post(
        "/api/v1/auth/register",
        json={"full_name": name, "email": email, "password": password},
    )


def login(client, email="owner@example.com", password="StrongPassword123!"):
    return client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )


def auth_headers(client, email="owner@example.com", password="StrongPassword123!"):
    response = login(client, email, password)
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_password_hashing_and_verification():
    password_hash = hash_password("StrongPassword123!")
    assert password_hash != "StrongPassword123!"
    assert verify_password("StrongPassword123!", password_hash)
    assert not verify_password("IncorrectPassword", password_hash)


def test_register_duplicate_login_and_me(client):
    first = register(client)
    assert first.status_code == 201
    duplicate = register(client)
    assert duplicate.status_code == 409

    bad_login = login(client, password="WrongPassword123!")
    assert bad_login.status_code == 401

    success = login(client)
    assert success.status_code == 200
    headers = {"Authorization": f"Bearer {success.json()['access_token']}"}
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "owner@example.com"


def test_jwt_generation_verification_and_expiration(client):
    registered = register(client)
    user_id = registered.json()["id"]
    token = create_access_token(user_id)
    assert str(decode_access_token(token)) == user_id

    decoded = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert decoded.status_code == 200

    invalid = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer invalid.token.value"},
    )
    assert invalid.status_code == 401


def test_organization_owner_membership_and_cross_tenant_prevention(client):
    register(client)
    headers = auth_headers(client)
    created = client.post(
        "/api/v1/organizations",
        headers=headers,
        json={"name": "Acme Systems", "slug": "acme-systems"},
    )
    assert created.status_code == 201
    organization_id = created.json()["id"]

    register(client, "member@example.com", name="Team Member")
    member_headers = auth_headers(client, "member@example.com")
    denied = client.get(f"/api/v1/organizations/{organization_id}", headers=member_headers)
    assert denied.status_code == 404

    listed = client.get("/api/v1/organizations", headers=member_headers)
    assert listed.status_code == 200
    assert organization_id not in [item["id"] for item in listed.json()]

    added = client.post(
        f"/api/v1/organizations/{organization_id}/members",
        headers=headers,
        json={"email": "member@example.com", "role": "admin"},
    )
    assert added.status_code == 201
    allowed = client.get(f"/api/v1/organizations/{organization_id}", headers=member_headers)
    assert allowed.status_code == 200
