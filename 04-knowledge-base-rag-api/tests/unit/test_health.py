"""Verify that the liveness endpoint works without configured external services."""

from fastapi.testclient import TestClient

from app.main import create_app


def test_health_returns_process_liveness() -> None:
    """Return HTTP 200 and a stable liveness payload without external credentials."""
    with TestClient(create_app(check_database=False)) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
