from fastapi.testclient import TestClient

import app.api.routes.health as health_routes
from app.main import app
from sample_services.mock_service import app as mock_app


client = TestClient(app)
mock_client = TestClient(mock_app)


def test_root():
    response = client.get("/")
    assert response.status_code == 200
    assert response.json()["name"] == "API Sentinel"


def test_liveness():
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "alive"}


def test_info():
    response = client.get("/api/v1/info")
    assert response.status_code == 200
    body = response.json()
    assert body["api_version"] == "v1"


def test_ready_when_dependencies_available(monkeypatch):
    async def database_available():
        return True

    async def redis_available():
        return True

    monkeypatch.setattr(health_routes, "check_database", database_available)
    monkeypatch.setattr(health_routes, "check_redis", redis_available)

    response = client.get("/api/v1/health/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


def test_unavailable_when_dependency_unavailable(monkeypatch):
    async def database_available():
        return True

    async def redis_available():
        return False

    monkeypatch.setattr(health_routes, "check_database", database_available)
    monkeypatch.setattr(health_routes, "check_redis", redis_available)

    response = client.get("/api/v1/health/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"


def test_correlation_id_is_generated_and_returned():
    response = client.get("/api/v1/health")
    assert response.headers["X-Correlation-ID"]


def test_correlation_id_is_preserved():
    correlation_id = "test-correlation-id"
    response = client.get(
        "/api/v1/health",
        headers={"X-Correlation-ID": correlation_id},
    )
    assert response.headers["X-Correlation-ID"] == correlation_id


def test_mock_product_endpoints():
    assert mock_client.get("/health").status_code == 200
    assert mock_client.get("/products").status_code == 200
    assert mock_client.get("/products/1").status_code == 200
