"""GET /search (Phase 3): my habits, goals, routines and steps, ranked, wildcards escaped."""

import uuid

from tests.test_entries import make_habit
from tests.test_goals import make_goal
from tests.test_routines import ROUTINES, make_routine

SEARCH = "/api/v1/search"


async def search(client, q, **params):
    response = await client.get(SEARCH, params={"q": q} | params)
    assert response.status_code == 200, response.text
    return [(item["kind"], item["title"], item["matchedIn"]) for item in response.json()]


async def test_finds_every_kind_ranked(user_client):
    await make_habit(user_client, title="Morning run")
    await make_habit(user_client, title="Read", description="Before the run home")
    await make_goal(user_client, title="Run 20 km this month")
    await make_routine(user_client, "Pre-run stretch")

    results = await search(user_client, "RUN")

    assert results == [
        ("GOAL", "Run 20 km this month", "TITLE"),  # starts with "run"
        ("HABIT", "Morning run", "TITLE"),  # contains it
        ("ROUTINE_ITEM", "Pre-run stretch", "TITLE"),
        ("HABIT", "Read", "DESCRIPTION"),  # only the description
    ]


async def test_a_step_result_says_which_routine_to_open(user_client):
    routine_id, _ = await make_routine(user_client, "Meditate")

    item = (await user_client.get(SEARCH, params={"q": "medit"})).json()[0]

    assert (item["kind"], item["routineId"]) == ("ROUTINE_ITEM", routine_id)


async def test_wildcards_are_plain_text(user_client):
    await make_habit(user_client, title="100% effort")
    await make_habit(user_client, title="1000 steps")
    await make_habit(user_client, title="my_habit")
    await make_habit(user_client, title="my habit")

    assert await search(user_client, "100%") == [("HABIT", "100% effort", "TITLE")]
    assert await search(user_client, "y_h") == [("HABIT", "my_habit", "TITLE")]  # "_" isn't "any character"
    assert await search(user_client, "\\") == []


async def test_only_my_live_rows(user_client, other_client):
    await make_habit(other_client, title="Yoga")
    deleted = await make_habit(user_client, title="Yoga")
    await user_client.delete(f"/api/v1/habits/{deleted}")
    routine_id, _ = await make_routine(user_client, "Yoga stretch")
    await user_client.delete(f"{ROUTINES}/{routine_id}")

    assert await search(user_client, "yoga") == []


async def test_limit_and_validation(user_client):
    for number in range(5):
        await make_habit(user_client, title=f"Walk {number}")

    assert len(await search(user_client, "walk", limit=3)) == 3
    assert await search(user_client, "   ") == []
    assert (await user_client.get(SEARCH)).status_code == 422
    assert (await user_client.get(SEARCH, params={"q": "x" * 101})).status_code == 422


async def test_needs_login(client):
    assert (await client.get(SEARCH, params={"q": str(uuid.uuid4())})).status_code == 401
