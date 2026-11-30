"""
Goals (Phase 3): progress counted in period windows (no reset job), manual
or derived from check-ins. Default clock: Monday 30 Nov 2026 in Karachi.
"""

import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Goal, GoalMode, GoalPeriod
from tests.test_entries import check_in, make_habit

GOALS = "/api/v1/goals"


async def make_goal(client, **changes) -> dict:
    goal_id = str(uuid.uuid4())
    body = {"title": "Read 12 books", "period": "MONTHLY", "targetCount": 12, "mode": "MANUAL"} | changes
    response = await client.put(f"{GOALS}/{goal_id}", json=body)
    assert response.status_code == 201, response.text
    return response.json()


# ------------------------------------------------------------ manual goals


async def test_a_manual_goal_starts_at_zero_in_its_window(user_client):
    goal = await make_goal(user_client)

    assert goal["progress"] == {
        "periodStart": "2026-11-01",
        "periodEnd": "2026-11-30",
        "count": 0,
        "target": 12,
        "completed": False,
    }


async def test_setting_progress_is_repeat_safe(user_client):
    goal = await make_goal(user_client, targetCount=4)
    url = f"{GOALS}/{goal['id']}/progress"

    await user_client.put(url, json={"count": 4})
    again = (await user_client.put(url, json={"count": 4})).json()  # a retry: still 4, not 8

    assert (again["progress"]["count"], again["progress"]["completed"]) == (4, True)


async def test_a_new_month_starts_at_zero_with_no_reset_job(user_client, frozen_clock):
    goal = await make_goal(user_client)
    await user_client.put(f"{GOALS}/{goal['id']}/progress", json={"count": 4})

    frozen_clock.set("2026-12-01T03:00:00Z")  # 1 December in Karachi
    december = (await user_client.get(f"{GOALS}/{goal['id']}")).json()["progress"]

    assert (december["periodStart"], december["count"]) == ("2026-12-01", 0)
    # November's count is still stored, under November's window:
    november = await user_client.put(f"{GOALS}/{goal['id']}/progress", json={"count": 5, "date": "2026-11-15"})
    assert november.json()["progress"]["count"] == 0  # the answer shows the CURRENT window


async def test_weekly_windows_follow_the_week_start(user_client):
    goal = await make_goal(user_client, period="WEEKLY")
    assert goal["progress"]["periodStart"] == "2026-11-30"  # Monday weeks

    await user_client.patch("/api/v1/settings", json={"weekStart": 7})
    sunday_weeks = (await user_client.get(f"{GOALS}/{goal['id']}")).json()["progress"]

    assert (sunday_weeks["periodStart"], sunday_weeks["periodEnd"]) == ("2026-11-29", "2026-12-05")


# ------------------------------------------------------------ derived goals


async def test_a_habit_goal_counts_that_habits_completed_days_this_week(user_client):
    gym = await make_habit(user_client, title="Gym", targetPerDay=2)
    other = await make_habit(user_client, title="Water")
    goal = await make_goal(user_client, title="Gym 4x", period="WEEKLY", targetCount=4, mode="HABIT", habitId=gym)

    await check_in(user_client, gym, "2026-11-29")  # last week (Sunday): not this window
    await check_in(user_client, gym, "2026-11-30")  # counts
    await check_in(user_client, gym, "2026-12-01", count=1)  # 1 of 2: not completed
    await check_in(user_client, other, "2026-11-30")  # another habit

    progress = (await user_client.get(f"{GOALS}/{goal['id']}")).json()["progress"]
    assert progress["count"] == 1


async def test_an_all_habits_goal_counts_every_habit_today(user_client):
    habits = [await make_habit(user_client, title=f"H{i}") for i in range(3)]
    goal = await make_goal(user_client, title="3 habits a day", period="DAILY", targetCount=3, mode="ALL_HABITS")

    for habit_id in habits[:2]:
        await check_in(user_client, habit_id, "2026-11-30")
    await user_client.put(f"/api/v1/habits/{habits[2]}/entries/2026-11-30", json={"status": "SKIPPED"})
    await user_client.delete(f"/api/v1/habits/{habits[1]}/entries/2026-11-30")  # undone: no longer counts

    progress = (await user_client.get(f"{GOALS}/{goal['id']}")).json()["progress"]
    assert (progress["count"], progress["completed"]) == (1, False)


async def test_a_future_dated_check_in_doesnt_count_yet(user_client):
    """An entry for 1 Dec (fine: it has begun in Kiribati) isn't in Sara's 30 Nov window."""
    habit = await make_habit(user_client)
    goal = await make_goal(user_client, period="DAILY", targetCount=1, mode="ALL_HABITS")
    await check_in(user_client, habit, "2026-12-01")

    assert (await user_client.get(f"{GOALS}/{goal['id']}")).json()["progress"]["count"] == 0


# ------------------------------------------------------------ rules


async def test_validation(user_client, other_client):
    async def status(**changes):
        body = {"title": "G", "period": "WEEKLY", "targetCount": 3} | changes
        return (await user_client.put(f"{GOALS}/{uuid.uuid4()}", json=body)).status_code

    theirs = await make_habit(other_client)
    assert await status(mode="HABIT") == 422  # no habit
    assert await status(mode="MANUAL", habitId=str(uuid.uuid4())) == 422  # habit on a manual goal
    assert await status(mode="HABIT", habitId=theirs) == 422  # not my habit
    assert await status(period="YEARLY") == 422
    assert await status(targetCount=0) == 422


async def test_only_manual_goals_take_a_count(user_client):
    goal = await make_goal(user_client, mode="ALL_HABITS")

    response = await user_client.put(f"{GOALS}/{goal['id']}/progress", json={"count": 3})

    assert (response.status_code, response.json()["code"]) == (422, "BUSINESS_RULE")


async def test_the_database_enforces_habit_matches_mode(db, user_client):
    user_id = (await user_client.get("/api/v1/auth/me")).json()["id"]
    db.add(
        Goal(
            id=uuid.uuid4(),
            user_id=uuid.UUID(user_id),
            title="Broken",
            period=GoalPeriod.DAILY,
            target_count=1,
            mode=GoalMode.HABIT,
            habit_id=None,
        )
    )
    with pytest.raises(IntegrityError, match="ck_goals_habit_matches_mode"):
        await db.commit()


async def test_delete_and_ownership(user_client, other_client):
    goal = await make_goal(user_client)

    assert (await other_client.get(f"{GOALS}/{goal['id']}")).status_code == 404
    assert (await user_client.delete(f"{GOALS}/{goal['id']}")).status_code == 204
    assert (await user_client.get(f"{GOALS}/{goal['id']}")).status_code == 410
    assert (await user_client.get(GOALS)).json() == []
