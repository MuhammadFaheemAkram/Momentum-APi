"""GET / PATCH /settings: the account's calendar and notification settings."""

SETTINGS = "/api/v1/settings"


async def test_defaults(user_client):
    response = await user_client.get(SETTINGS)

    assert response.status_code == 200
    body = response.json()
    assert body["timeZone"] == "Asia/Karachi"
    assert body["weekStart"] == 1
    assert body["notificationsEnabled"] is True
    assert body["dailySummaryEnabled"] is True
    assert body["dailySummaryTime"] == "21:00"  # hours and minutes, not "21:00:00"
    assert body["version"] == 1


async def test_only_the_sent_fields_change(user_client):
    response = await user_client.patch(SETTINGS, json={"timeZone": "Europe/London", "weekStart": 7})

    body = response.json()
    assert (body["timeZone"], body["weekStart"]) == ("Europe/London", 7)
    assert body["dailySummaryTime"] == "21:00"  # untouched
    assert body["version"] == 2


async def test_the_version_moves_only_on_a_real_change(user_client):
    """The apps send the time zone at every start; that mustn't look like an edit."""
    for _ in range(3):
        response = await user_client.patch(SETTINGS, json={"timeZone": "Asia/Karachi"})
        assert response.json()["version"] == 1

    response = await user_client.patch(SETTINGS, json={"dailySummaryTime": "21:30"})
    assert response.json()["version"] == 2
    assert response.json()["dailySummaryTime"] == "21:30"


async def test_null_is_ignored(user_client):
    response = await user_client.patch(SETTINGS, json={"timeZone": None})

    assert response.status_code == 200
    assert response.json()["timeZone"] == "Asia/Karachi"


async def test_validation(user_client):
    async def field_error(body: dict) -> str:
        response = await user_client.patch(SETTINGS, json=body)
        assert response.status_code == 422, body
        return response.json()["errors"][0]["field"]

    assert await field_error({"timeZone": "Asia/Atlantis"}) == "timeZone"
    assert await field_error({"weekStart": 0}) == "weekStart"
    assert await field_error({"weekStart": 8}) == "weekStart"
    assert await field_error({"dailySummaryTime": "21:00:30"}) == "dailySummaryTime"  # no seconds
    assert await field_error({"dailySummaryTime": "21:00+05:00"}) == "dailySummaryTime"  # no zone
    assert await field_error({"theme": "DARK"}) == "theme"  # the theme stays on the phone


async def test_settings_are_private(user_client, other_client):
    await user_client.patch(SETTINGS, json={"weekStart": 6})

    assert (await other_client.get(SETTINGS)).json()["weekStart"] == 1


async def test_needs_login(client):
    assert (await client.get(SETTINGS)).status_code == 401
