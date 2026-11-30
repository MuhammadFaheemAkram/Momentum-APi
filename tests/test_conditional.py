"""
Phase 4: conditional requests (app/core/http_cache.py).
  reads:  ETag (weak, from the body) + If-None-Match -> 304
  writes: If-Match: "<version>" -> 412 when someone changed it meanwhile
"""

import uuid

from tests.test_entries import check_in, make_habit
from tests.test_goals import make_goal
from tests.test_routines import ROUTINES, make_routine

HABITS = "/api/v1/habits"


def habit_body(**changes) -> dict:
    return {"title": "Walk", "category": "HEALTH", "schedule": {"kind": "DAILY"}, "startDate": "2026-11-01"} | changes


# ------------------------------------------------------------ reads: 304


async def test_an_unchanged_habit_is_a_304(user_client):
    habit = await make_habit(user_client)
    first = await user_client.get(f"{HABITS}/{habit}")
    etag = first.headers["ETag"]

    again = await user_client.get(f"{HABITS}/{habit}", headers={"If-None-Match": etag})

    assert etag.startswith('W/"')
    assert first.headers["Cache-Control"] == "private, no-cache"
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["ETag"] == etag


async def test_a_check_in_changes_the_etag(user_client):
    """The habit row didn't change, but its stats did: the body-based ETag notices."""
    habit = await make_habit(user_client)
    etag = (await user_client.get(f"{HABITS}/{habit}")).headers["ETag"]

    await check_in(user_client, habit, "2026-11-30")
    after = await user_client.get(f"{HABITS}/{habit}", headers={"If-None-Match": etag})

    assert after.status_code == 200
    assert after.headers["ETag"] != etag
    assert after.json()["stats"]["completedToday"] is True


async def test_midnight_changes_the_etag_without_any_write(user_client, frozen_clock):
    """Derived data changes with time alone (asOf, grace): that's why the tag hashes the body."""
    await make_habit(user_client)
    etag = (await user_client.get("/api/v1/today")).headers["ETag"]

    frozen_clock.set("2026-12-01T03:00:00Z")  # the next day in Karachi

    assert (await user_client.get("/api/v1/today", headers={"If-None-Match": etag})).status_code == 200


async def test_lists_and_other_reads_support_304(user_client):
    await make_habit(user_client)
    await make_goal(user_client)
    await make_routine(user_client, "Bed")

    for url in (HABITS, "/api/v1/today", "/api/v1/settings", "/api/v1/goals", ROUTINES, "/api/v1/achievements"):
        first = await user_client.get(url)
        again = await user_client.get(url, headers={"If-None-Match": first.headers["ETag"]})
        assert again.status_code == 304, url


async def test_the_304_body_matches_the_normal_json(user_client):
    """conditional_json writes the bytes itself: they must be exactly what FastAPI would send."""
    await make_habit(user_client)

    body = (await user_client.get(HABITS)).json()

    assert body[0]["schedule"] == {"kind": "DAILY"}
    assert body[0]["reminderTime"] is None
    assert body[0]["stats"]["streakUnit"] == "DAYS"


# ------------------------------------------------------------ writes: 412


async def test_put_with_the_current_version_succeeds(user_client):
    habit_id = str(uuid.uuid4())
    created = await user_client.put(f"{HABITS}/{habit_id}", json=habit_body())
    version = created.json()["version"]
    assert created.headers["ETag"] == f'"{version}"'

    updated = await user_client.put(
        f"{HABITS}/{habit_id}", json=habit_body(title="Run"), headers={"If-Match": f'"{version}"'}
    )

    assert updated.status_code == 200
    assert updated.headers["ETag"] == f'"{updated.json()["version"]}"'


async def test_the_lost_update_is_now_refused(user_client):
    """
    Phase 1's known gap, closed: the phone and the tablet both loaded the
    habit; the phone renames it; the tablet's PUT of its OLD copy says which
    version it edited, and gets 412 instead of silently erasing "Run".
    """
    habit_id = str(uuid.uuid4())
    loaded = (await user_client.put(f"{HABITS}/{habit_id}", json=habit_body(title="Walk"))).json()["version"]

    phone = await user_client.put(
        f"{HABITS}/{habit_id}", json=habit_body(title="Run"), headers={"If-Match": f'"{loaded}"'}
    )
    tablet = await user_client.put(
        f"{HABITS}/{habit_id}", json=habit_body(title="Walk", color="#FF5722"), headers={"If-Match": f'"{loaded}"'}
    )

    assert phone.status_code == 200
    assert (tablet.status_code, tablet.json()["code"]) == (412, "PRECONDITION_FAILED")
    assert tablet.headers["ETag"] == f'"{phone.json()["version"]}"'  # "it's at this version now"
    assert (await user_client.get(f"{HABITS}/{habit_id}")).json()["title"] == "Run"  # nothing lost


async def test_patch_and_delete_check_it_too(user_client):
    habit = await make_habit(user_client)
    version = (await user_client.get(f"{HABITS}/{habit}")).json()["version"]
    await user_client.patch(f"{HABITS}/{habit}", json={"title": "Changed elsewhere"})

    stale_patch = await user_client.patch(f"{HABITS}/{habit}", json={"title": "x"}, headers={"If-Match": f'"{version}"'})
    stale_delete = await user_client.delete(f"{HABITS}/{habit}", headers={"If-Match": f'"{version}"'})

    assert (stale_patch.status_code, stale_delete.status_code) == (412, 412)
    assert (await user_client.get(f"{HABITS}/{habit}")).status_code == 200  # still there


async def test_a_retried_delete_is_still_204(user_client):
    """The first DELETE succeeded but its answer was lost; the retry carries the same (now old) If-Match."""
    habit = await make_habit(user_client)
    version = (await user_client.get(f"{HABITS}/{habit}")).json()["version"]
    headers = {"If-Match": f'"{version}"'}

    assert (await user_client.delete(f"{HABITS}/{habit}", headers=headers)).status_code == 204
    assert (await user_client.delete(f"{HABITS}/{habit}", headers=headers)).status_code == 204


async def test_if_match_star_and_missing_rows(user_client):
    new_id = str(uuid.uuid4())

    assert (await user_client.put(f"{HABITS}/{new_id}", json=habit_body(), headers={"If-Match": "*"})).status_code == 412
    assert (await user_client.put(f"{HABITS}/{new_id}", json=habit_body(), headers={"If-Match": '"1"'})).status_code == 412
    assert (await user_client.put(f"{HABITS}/{new_id}", json=habit_body())).status_code == 201  # no header: no check
    star = await user_client.put(f"{HABITS}/{new_id}", json=habit_body(title="x"), headers={"If-Match": "*"})
    assert star.status_code == 200  # "*" = "if it exists"


async def test_a_weak_or_malformed_tag_never_matches(user_client):
    """A precondition the server doesn't understand must fail, not be ignored."""
    habit = await make_habit(user_client)
    version = (await user_client.get(f"{HABITS}/{habit}")).json()["version"]
    weak_body_tag = (await user_client.get(f"{HABITS}/{habit}")).headers["ETag"]

    for header in (f'W/"{version}"', str(version), weak_body_tag, "garbage"):
        response = await user_client.patch(f"{HABITS}/{habit}", json={"title": "x"}, headers={"If-Match": header})
        assert response.status_code == 412, header
    listed = await user_client.patch(f"{HABITS}/{habit}", json={"title": "y"}, headers={"If-Match": f'"1", "{version}"'})
    assert listed.status_code == 200  # a list matches if ANY tag does


async def test_settings_goals_and_routines(user_client):
    settings = (await user_client.get("/api/v1/settings")).json()
    goal = await make_goal(user_client)
    routine_id, (bed,) = await make_routine(user_client, "Bed")
    routine = (await user_client.get(f"{ROUTINES}/{routine_id}")).json()
    stale = {"If-Match": '"999999"'}

    assert (await user_client.patch("/api/v1/settings", json={"weekStart": 7}, headers=stale)).status_code == 412
    assert (
        await user_client.patch("/api/v1/settings", json={"weekStart": 7}, headers={"If-Match": f'"{settings["version"]}"'})
    ).status_code == 200
    goal_body = {"title": "G", "period": "WEEKLY", "targetCount": 3}
    assert (await user_client.put(f"/api/v1/goals/{goal['id']}", json=goal_body, headers=stale)).status_code == 412
    assert (await user_client.delete(f"/api/v1/goals/{goal['id']}", headers=stale)).status_code == 412
    routine_body = {"title": "R", "period": "EVENING"}
    assert (await user_client.put(f"{ROUTINES}/{routine_id}", json=routine_body, headers=stale)).status_code == 412
    item_version = routine["items"][0]["version"]
    assert (
        await user_client.put(f"{ROUTINES}/{routine_id}/items/{bed}", json={"title": "B"}, headers=stale)
    ).status_code == 412
    assert (
        await user_client.put(
            f"{ROUTINES}/{routine_id}/items/{bed}", json={"title": "B"}, headers={"If-Match": f'"{item_version}"'}
        )
    ).status_code == 200
