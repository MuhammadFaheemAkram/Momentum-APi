"""
Check-ins over HTTP (Phase 2): PUT / DELETE / GET entries, stats on habits,
GET /today, and what travel and daylight saving do to "today".

The default clock (conftest): 2026-11-30 12:00 UTC = 17:00 in Karachi,
Monday 30 November for Sara (user_client).
"""

import asyncio
import uuid
from datetime import date

from app.models import HabitEntry
from app.repositories import EntryRepository
from tests.conftest import TestSessionLocal

HABITS = "/api/v1/habits"
TODAY = "/api/v1/today"


async def make_habit(client, start="2026-11-01", **changes) -> str:
    habit_id = str(uuid.uuid4())
    body = {"title": "Drink water", "category": "HEALTH", "schedule": {"kind": "DAILY"}, "startDate": start}
    body.update(changes)
    response = await client.put(f"{HABITS}/{habit_id}", json=body)
    assert response.status_code == 201, response.text
    return habit_id


async def check_in(client, habit_id, day, **body):
    return await client.put(f"{HABITS}/{habit_id}/entries/{day}", json={"status": "DONE"} | body)


# ------------------------------------------------------------ recording a day


async def test_a_tick_records_the_day_and_returns_the_new_streak(user_client):
    habit_id = await make_habit(user_client)
    await check_in(user_client, habit_id, "2026-11-28")
    await check_in(user_client, habit_id, "2026-11-29")

    response = await check_in(user_client, habit_id, "2026-11-30")

    assert response.status_code == 201
    body = response.json()
    assert body["entry"] == body["entry"] | {"localDate": "2026-11-30", "status": "DONE", "count": 1}
    stats = body["habit"]["stats"]
    assert (stats["currentStreak"], stats["streakUnit"], stats["asOf"]) == (3, "DAYS", "2026-11-30")
    assert stats["completedToday"] is True


async def test_count_defaults_to_the_daily_target(user_client):
    habit_id = await make_habit(user_client, targetPerDay=8)

    full = (await check_in(user_client, habit_id, "2026-11-30")).json()
    partial = (await check_in(user_client, habit_id, "2026-11-30", count=3)).json()

    assert full["entry"]["count"] == 8
    assert full["habit"]["stats"]["completedToday"] is True
    assert partial["entry"]["count"] == 3
    assert partial["habit"]["stats"]["completedToday"] is False  # 3 of 8 glasses
    assert partial["entry"]["version"] > full["entry"]["version"]


async def test_the_same_check_in_twice_changes_nothing(user_client):
    habit_id = await make_habit(user_client)
    first = await check_in(user_client, habit_id, "2026-11-30", note="with lemon")

    again = await check_in(user_client, habit_id, "2026-11-30", note="with lemon")

    assert again.status_code == 200
    assert again.json()["entry"]["version"] == first.json()["entry"]["version"]


async def test_two_phones_tick_the_same_day_at_once(user_client, monkeypatch):
    """
    The habit lock makes them take turns: one row (the day is the key), one 201.

    FORCING THE RACE: without help, this test also passed with the habit lock
    REMOVED (checked 3 of 3), so it proved nothing. A 0.2 s pause after
    reading the entry makes both requests see "no entry yet" before either
    inserts, unless the lock holds the second one back. Without the lock it
    now fails with a 409 (two INSERTs of the same primary key).
    """
    original = EntryRepository.get

    async def slow_get(self, habit_id, local_date):
        entry = await original(self, habit_id, local_date)
        await asyncio.sleep(0.2)
        return entry

    monkeypatch.setattr(EntryRepository, "get", slow_get)
    habit_id = await make_habit(user_client)

    responses = await asyncio.gather(
        check_in(user_client, habit_id, "2026-11-30"), check_in(user_client, habit_id, "2026-11-30")
    )

    assert sorted(r.status_code for r in responses) == [200, 201]


async def test_skipped_is_neutral_and_has_no_count(user_client):
    habit_id = await make_habit(user_client)
    await check_in(user_client, habit_id, "2026-11-28")
    await user_client.put(f"{HABITS}/{habit_id}/entries/2026-11-29", json={"status": "SKIPPED", "note": "ill"})

    response = await check_in(user_client, habit_id, "2026-11-30")

    assert response.json()["habit"]["stats"]["currentStreak"] == 2  # the skip didn't break it
    bad = await user_client.put(f"{HABITS}/{habit_id}/entries/2026-11-27", json={"status": "SKIPPED", "count": 2})
    assert bad.status_code == 422


async def test_validation(user_client):
    habit_id = await make_habit(user_client)

    assert (await check_in(user_client, habit_id, "2026-11-30", count=0)).status_code == 422
    assert (await check_in(user_client, habit_id, "2026-11-30", count=1001)).status_code == 422
    assert (await check_in(user_client, habit_id, "2026-13-01")).status_code == 422
    assert (await user_client.put(f"{HABITS}/{habit_id}/entries/2026-11-30", json={"status": "MAYBE"})).status_code == 422
    assert (await check_in(user_client, habit_id, "2026-11-30", mood="great")).status_code == 422


async def test_not_before_the_start_date(user_client):
    habit_id = await make_habit(user_client, start="2026-11-15")

    response = await check_in(user_client, habit_id, "2026-11-14")

    assert response.status_code == 422
    assert response.json()["code"] == "BUSINESS_RULE"


async def test_not_a_day_that_has_not_begun_anywhere(user_client, frozen_clock):
    """
    12:00 UTC on 30 Nov = 02:00 on 1 Dec in Kiribati (UTC+14). 1 December has
    begun somewhere, so it's accepted; 2 December hasn't begun anywhere.
    """
    habit_id = await make_habit(user_client)

    assert (await check_in(user_client, habit_id, "2026-12-01")).status_code == 201
    assert (await check_in(user_client, habit_id, "2026-12-02")).status_code == 422


async def test_ownership_and_deleted_habits(user_client, other_client):
    habit_id = await make_habit(user_client)

    assert (await check_in(other_client, habit_id, "2026-11-30")).status_code == 404
    assert (await other_client.get(f"{HABITS}/{habit_id}/entries")).status_code == 404

    await user_client.delete(f"{HABITS}/{habit_id}")
    assert (await check_in(user_client, habit_id, "2026-11-30")).status_code == 410


# ------------------------------------------------------------ undo


async def test_undo_leaves_a_tombstone_and_the_same_day_can_come_back(user_client):
    habit_id = await make_habit(user_client)
    ticked = (await check_in(user_client, habit_id, "2026-11-30")).json()["entry"]["version"]

    undo = await user_client.delete(f"{HABITS}/{habit_id}/entries/2026-11-30")
    again = await user_client.delete(f"{HABITS}/{habit_id}/entries/2026-11-30")

    assert (undo.status_code, again.status_code) == (204, 204)
    assert (await user_client.get(f"{HABITS}/{habit_id}")).json()["stats"]["todayStatus"] is None
    async with TestSessionLocal() as session:
        row = await session.get(HabitEntry, (uuid.UUID(habit_id), date(2026, 11, 30)))
    assert row.deleted_at is not None and row.version > ticked

    revived = await check_in(user_client, habit_id, "2026-11-30")
    assert revived.status_code == 201  # a new check-in for the user...
    assert revived.json()["entry"]["version"] > row.version  # ...on the SAME row, newer version


async def test_undo_of_nothing_is_404(user_client):
    habit_id = await make_habit(user_client)

    assert (await user_client.delete(f"{HABITS}/{habit_id}/entries/2026-11-30")).status_code == 404


# ------------------------------------------------------------ history


async def test_history_defaults_to_the_last_30_days(user_client):
    habit_id = await make_habit(user_client, start="2026-10-01")
    for day in ("2026-10-31", "2026-11-01", "2026-11-30"):
        await check_in(user_client, habit_id, day)

    default = (await user_client.get(f"{HABITS}/{habit_id}/entries")).json()
    ranged = (await user_client.get(f"{HABITS}/{habit_id}/entries", params={"from": "2026-10-01", "to": "2026-10-31"})).json()

    assert [entry["localDate"] for entry in default] == ["2026-11-01", "2026-11-30"]
    assert [entry["localDate"] for entry in ranged] == ["2026-10-31"]


async def test_history_range_rules(user_client):
    habit_id = await make_habit(user_client)
    url = f"{HABITS}/{habit_id}/entries"

    assert (await user_client.get(url, params={"from": "2026-11-30", "to": "2026-11-01"})).status_code == 422
    assert (await user_client.get(url, params={"from": "2025-01-01", "to": "2026-11-30"})).status_code == 422


# ------------------------------------------------------------ stats on every habit


async def test_every_habit_response_has_stats(user_client):
    habit_id = await make_habit(user_client)
    await check_in(user_client, habit_id, "2026-11-29")

    listed = (await user_client.get(HABITS)).json()[0]["stats"]
    single = (await user_client.get(f"{HABITS}/{habit_id}")).json()["stats"]
    patched = (await user_client.patch(f"{HABITS}/{habit_id}", json={"title": "Water"})).json()["stats"]

    assert listed == single == patched
    assert single["currentStreak"] == 1  # yesterday done, today still open (grace)
    assert single["completionRate"] == round(1 / 29, 4)  # 1 Nov - 29 Nov due, today pending


async def test_weekly_habits_report_the_week(user_client):
    habit_id = await make_habit(user_client, schedule={"kind": "WEEKLY_TARGET", "timesPerWeek": 3})

    stats = (await check_in(user_client, habit_id, "2026-11-30")).json()["habit"]["stats"]

    assert (stats["streakUnit"], stats["weekDone"], stats["weekTarget"]) == ("WEEKS", 1, 3)


async def test_week_start_comes_from_settings(user_client):
    """Monday 30 Nov: with Monday weeks it's a new week; with Sunday weeks, Sunday's run counts."""
    habit_id = await make_habit(user_client, schedule={"kind": "WEEKLY_TARGET", "timesPerWeek": 2})
    await check_in(user_client, habit_id, "2026-11-29")  # Sunday

    monday_weeks = (await user_client.get(f"{HABITS}/{habit_id}")).json()["stats"]
    await user_client.patch("/api/v1/settings", json={"weekStart": 7})
    sunday_weeks = (await user_client.get(f"{HABITS}/{habit_id}")).json()["stats"]

    assert monday_weeks["weekDone"] == 0
    assert sunday_weeks["weekDone"] == 1


# ------------------------------------------------------------ today


async def test_today_lists_only_what_is_due(user_client):
    daily = await make_habit(user_client, title="Water")
    await make_habit(user_client, title="Tuesday class", schedule={"kind": "WEEKDAYS", "weekdays": [2]})
    weekly = await make_habit(user_client, title="Gym", schedule={"kind": "WEEKLY_TARGET", "timesPerWeek": 1})
    archived = await make_habit(user_client, title="Old", isArchived=True)
    await make_habit(user_client, title="Next year", start="2027-01-01")

    body = (await user_client.get(TODAY)).json()

    assert (body["date"], body["timeZone"]) == ("2026-11-30", "Asia/Karachi")
    assert [habit["title"] for habit in body["habits"]] == ["Water", "Gym"]
    assert archived not in [habit["id"] for habit in body["habits"]]
    assert {habit["id"] for habit in body["habits"]} == {daily, weekly}


async def test_a_met_weekly_target_leaves_today_after_that_day(user_client, frozen_clock):
    weekly = await make_habit(user_client, title="Gym", schedule={"kind": "WEEKLY_TARGET", "timesPerWeek": 1})
    await check_in(user_client, weekly, "2026-11-30")

    on_the_day = (await user_client.get(TODAY)).json()["habits"]
    frozen_clock.set("2026-12-01T12:00:00Z")
    next_day = (await user_client.get(TODAY)).json()["habits"]

    assert [habit["stats"]["completedToday"] for habit in on_the_day] == [True]  # still shown, ticked
    assert next_day == []  # the week is done


# ------------------------------------------------------------ travel and DST


async def test_today_follows_the_users_zone(user_client, frozen_clock):
    """20:00 UTC on 30 Nov: already 1 Dec in Karachi, still 30 Nov in London."""
    frozen_clock.set("2026-11-30T20:00:00Z")

    karachi = (await user_client.get(TODAY)).json()["date"]
    await user_client.patch("/api/v1/settings", json={"timeZone": "Europe/London"})
    london = (await user_client.get(TODAY)).json()["date"]

    assert (karachi, london) == ("2026-12-01", "2026-11-30")


async def test_flying_west_doesnt_move_a_check_in(user_client, frozen_clock):
    """
    The iOS bug from the time lab, fixed: Sara ticks 1 Dec in Karachi, then
    flies to London (still 30 Nov there). Her entry stays dated 1 Dec. It
    simply isn't "today" yet in London, and it's not lost or moved.
    """
    frozen_clock.set("2026-11-30T20:00:00Z")  # 01:00 on 1 Dec in Karachi
    habit_id = await make_habit(user_client)
    await check_in(user_client, habit_id, "2026-11-30")
    await check_in(user_client, habit_id, "2026-12-01")

    await user_client.patch("/api/v1/settings", json={"timeZone": "Europe/London"})
    in_london = (await user_client.get(f"{HABITS}/{habit_id}")).json()["stats"]
    frozen_clock.set("2026-12-01T09:00:00Z")  # the next morning in London
    next_morning = (await user_client.get(f"{HABITS}/{habit_id}")).json()["stats"]
    dates = [entry["localDate"] for entry in (await user_client.get(f"{HABITS}/{habit_id}/entries", params={"to": "2026-12-01"})).json()]

    assert in_london["asOf"] == "2026-11-30"
    assert in_london["completedToday"] is True  # 30 Nov was done too
    assert next_morning["completedToday"] is True  # and 1 Dec is there when the day comes
    assert next_morning["currentStreak"] >= 2
    assert dates[-2:] == ["2026-11-30", "2026-12-01"]


async def test_a_streak_across_the_spring_dst_night(user_client, frozen_clock):
    """Berlin, 28 March 2027 lasts 23 hours. It's still exactly one day in a streak."""
    await user_client.patch("/api/v1/settings", json={"timeZone": "Europe/Berlin"})
    frozen_clock.set("2027-03-29T10:00:00Z")
    habit_id = await make_habit(user_client, start="2027-03-26")
    for day in ("2027-03-26", "2027-03-27", "2027-03-28", "2027-03-29"):
        await check_in(user_client, habit_id, day)

    stats = (await user_client.get(f"{HABITS}/{habit_id}")).json()["stats"]

    assert (stats["currentStreak"], stats["completionRate"]) == (4, 1.0)

