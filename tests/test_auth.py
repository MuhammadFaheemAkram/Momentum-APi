"""Registration, login, the current user and login rate limits (ported from Evently)."""

import asyncio

from sqlalchemy import select

from app.core.config import settings
from app.models import User, UserSettings
from tests.conftest import TEST_PASSWORD, TestSessionLocal, bearer, create_user, login, make_client

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"


async def register(client, email="sara@example.com", **extra):
    body = {"email": email, "password": TEST_PASSWORD, "fullName": "Sara Ahmed"} | extra
    return await client.post(REGISTER, json=body)


async def test_register_creates_the_user_and_their_settings(client):
    response = await register(client, email="  Sara@Example.COM ", timeZone="Asia/Karachi")

    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "sara@example.com"
    assert body["isActive"] is True
    assert "password" not in response.text and "hashed" not in response.text

    # The settings row is created in the SAME transaction, with the phone's zone.
    async with TestSessionLocal() as session:
        stored = await session.get(UserSettings, body["id"])
    assert stored.time_zone == "Asia/Karachi"
    assert (stored.week_start, stored.version) == (1, 1)


async def test_time_zone_defaults_to_utc(client):
    body = (await register(client)).json()

    async with TestSessionLocal() as session:
        stored = await session.get(UserSettings, body["id"])
    assert stored.time_zone == "UTC"


async def test_unknown_fields_are_rejected(client):
    """Mass assignment: an unexpected field is REJECTED (422), not silently ignored."""
    response = await register(client, isActive=False)

    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "isActive"


async def test_duplicate_email_is_409(client):
    await register(client)

    response = await register(client, email="SARA@example.com")

    assert response.status_code == 409
    assert response.json()["code"] == "CONFLICT"


async def test_two_registrations_at_the_same_moment(client):
    """Both pass the "email free?" check; the UNIQUE constraint stops the second INSERT."""
    responses = await asyncio.gather(register(client), register(client))

    assert sorted(r.status_code for r in responses) == [201, 409]
    async with TestSessionLocal() as session:
        assert len((await session.scalars(select(UserSettings))).all()) == 1  # no orphan settings


async def test_validation(client):
    assert (await register(client, password="short")).status_code == 422
    assert (await register(client, email="not-an-email")).status_code == 422
    response = await register(client, timeZone="Mars/Olympus")
    assert response.status_code == 422
    assert "IANA" in response.json()["errors"][0]["message"]
    # An offset is not a zone: it can't know about daylight saving.
    assert (await register(client, timeZone="+05:00")).status_code == 422


async def test_login_and_me(client):
    await register(client)

    tokens = await login(client, "sara@example.com")
    response = await client.get(ME, headers=bearer(tokens))

    assert tokens["token_type"] == "bearer"
    assert response.status_code == 200
    assert response.json()["fullName"] == "Sara Ahmed"


async def test_wrong_password_and_unknown_email_look_the_same(client):
    await register(client)

    wrong = await client.post(LOGIN, data={"username": "sara@example.com", "password": "wrong-password"})
    unknown = await client.post(LOGIN, data={"username": "nobody@example.com", "password": TEST_PASSWORD})

    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["detail"] == unknown.json()["detail"] == "Incorrect email or password."


async def test_me_needs_a_valid_token(client):
    assert (await client.get(ME)).status_code == 401
    bad = await client.get(ME, headers={"Authorization": "Bearer not-a-jwt"})
    assert bad.status_code == 401
    assert bad.headers["WWW-Authenticate"] == "Bearer"


async def test_update_name(user_client):
    response = await user_client.patch(ME, json={"fullName": "  Sara A.  "})

    assert response.status_code == 200
    assert response.json()["fullName"] == "Sara A."
    # The time zone is a SETTING now (PATCH /settings), not part of the profile.
    assert (await user_client.patch(ME, json={"timeZone": "Europe/London"})).status_code == 422


async def test_a_disabled_user_gets_403(client):
    user = await create_user("gone@example.com")
    tokens = await login(client, "gone@example.com")

    async with TestSessionLocal() as session:
        stored = await session.get(User, user.id)
        stored.is_active = False
        await session.commit()

    async with make_client(bearer(tokens)) as disabled:
        response = await disabled.get(ME)

    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"


# ------------------------------------------------------------ rate limits


async def attempt(client, email, password=TEST_PASSWORD):
    return await client.post(LOGIN, data={"username": email, "password": password})


async def test_failed_logins_count_too(client):
    """
    THE TRAP from app/core/rate_limit.py: a failed login rolls back its
    transaction. If the counter were in it, wrong passwords would never count.
    """
    await create_user("victim@example.com")

    statuses = []
    for _ in range(6):
        statuses.append((await attempt(client, "victim@example.com", "wrong-password")).status_code)

    assert statuses == [401, 401, 401, 401, 401, 429]
    blocked = await attempt(client, "victim@example.com")  # even WITH the right password, for now
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "RATE_LIMITED"
    assert 1 <= int(blocked.headers["Retry-After"]) <= 61


async def test_concurrent_attempts_are_counted_exactly(client, monkeypatch):
    """20 logins AT ONCE against a limit of 10: exactly 10 get through (an atomic counter)."""
    monkeypatch.setattr(settings, "login_limit_per_email_per_minute", 10)
    await create_user("busy@example.com")

    responses = await asyncio.gather(*[attempt(client, "busy@example.com", "wrong-password") for _ in range(20)])

    statuses = [response.status_code for response in responses]
    assert (statuses.count(401), statuses.count(429)) == (10, 10)
