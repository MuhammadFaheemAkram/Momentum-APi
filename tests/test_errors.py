"""The one error shape and the request id (carried over from Evently)."""

from app.api.deps import get_habit_service
from app.main import app


async def test_unknown_url_uses_the_error_shape(client):
    response = await client.get("/api/v1/nothing-here", headers={"X-Request-ID": "my-id-123"})

    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found", "code": "NOT_FOUND", "requestId": "my-id-123"}
    assert response.headers["X-Request-ID"] == "my-id-123"


async def test_a_fake_request_id_is_replaced(client):
    """Only id-like values are kept: nobody can write fake lines into our logs."""
    response = await client.get("/health", headers={"X-Request-ID": "evil\nINFO fake log line"})

    assert response.headers["X-Request-ID"] != "evil\nINFO fake log line"
    assert len(response.headers["X-Request-ID"]) == 32


async def test_wrong_method_is_405(client):
    response = await client.post("/api/v1/habits")

    assert response.status_code == 405
    assert response.json()["code"] == "METHOD_NOT_ALLOWED"


async def test_a_crash_is_a_safe_500(user_client):
    async def broken_service():
        raise RuntimeError("secret internal detail")

    app.dependency_overrides[get_habit_service] = broken_service
    try:
        response = await user_client.get("/api/v1/habits")
    finally:
        del app.dependency_overrides[get_habit_service]

    assert response.status_code == 500
    assert response.json()["code"] == "INTERNAL_ERROR"
    assert "secret" not in response.text


async def test_health(client):
    response = await client.get("/health")

    assert response.json() == {"status": "ok", "database": "ok"}
