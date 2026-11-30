"""
Phase 6: GET /dashboard, GET /analytics, GET /habits/{id}/calendar.

Default clock: Monday 30 Nov 2026, 17:00 in Sara's Karachi; weeks start on
Monday, so "this week" is 30 Nov - 6 Dec. Every expected number below is
worked out by hand in the test.
"""

import uuid

from tests.test_entries import check_in, make_habit

HABITS = "/api/v1/habits"


async def dashboard(client) -> dict:
    response = await client.get("/api/v1/dashboard")
    assert response.status_code == 200, response.text
    return response.json()


async def analytics(client, **params) -> dict:
    response = await client.get("/api/v1/analytics", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def calendar(client, habit_id, **params) -> dict:
    response = await client.get(f"{HABITS}/{habit_id}/calendar", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def days(series: list[dict]) -> list[tuple[str, int, int]]:
    return [(day["date"][5:], day["due"], day["done"]) for day in series]


async def two_habits(client) -> tuple[str, str]:
    """
    A: daily since 24 Nov, done every day including today (7 in a row).
    B: daily since 24 Nov, missed 24-26, SKIPPED 27, done 28-29, not yet today.
    """
    a = await make_habit(client, start="2026-11-24", title="A")
    b = await make_habit(client, start="2026-11-24", title="B")
    for day in range(24, 31):
        await check_in(client, a, f"2026-11-{day}")
    await check_in(client, b, "2026-11-27", status="SKIPPED")
    await check_in(client, b, "2026-11-28")
    await check_in(client, b, "2026-11-29")
    return a, b


# ------------------------------------------------------------ dashboard


async def test_a_new_account_has_an_empty_dashboard(user_client):
    body = await dashboard(user_client)

    assert (body["date"], body["timeZone"], body["activeHabits"]) == ("2026-11-30", "Asia/Karachi", 0)
    assert body["today"] == {"date": "2026-11-30", "due": 0, "done": 0, "rate": None}
    assert (body["consistency"], body["bestCurrentStreak"]) == (None, None)
    assert len(body["last7Days"]) == 7 and all(day["due"] == 0 for day in body["last7Days"])


async def test_the_dashboard_numbers(user_client):
    a, _ = await two_habits(user_client)

    body = await dashboard(user_client)

    assert body["today"] == {"date": "2026-11-30", "due": 2, "done": 1, "rate": 0.5}
    assert days(body["last7Days"]) == [
        ("11-24", 2, 1),
        ("11-25", 2, 1),
        ("11-26", 2, 1),
        ("11-27", 1, 1),  # B skipped: a neutral day, not due
        ("11-28", 2, 2),
        ("11-29", 2, 2),
        ("11-30", 2, 1),  # B isn't done YET: today counts as due
    ]
    assert body["bestCurrentStreak"] == {"habitId": a, "title": "A", "length": 7, "unit": "DAYS"}
    # A: 7 of 7. B: 2 of 5 (24-26 missed, 28-29 done; 27 skipped and today's grace don't count).
    # The mean of 1.0 and 0.4 = 0.7.
    assert body["consistency"] == 70


async def test_weekday_and_weekly_habits_count_only_real_due_days(user_client):
    """Mon/Wed/Fri habit + a bonus Tuesday; a 3x-a-week habit done on Thursday only."""
    mwf = await make_habit(user_client, start="2026-11-23", schedule={"kind": "WEEKDAYS", "weekdays": [1, 3, 5]})
    weekly = await make_habit(user_client, start="2026-11-23", schedule={"kind": "WEEKLY_TARGET", "timesPerWeek": 3})
    await check_in(user_client, mwf, "2026-11-24")  # Tuesday: a bonus
    await check_in(user_client, mwf, "2026-11-25")  # Wednesday
    await check_in(user_client, weekly, "2026-11-26")  # Thursday

    body = await dashboard(user_client)

    assert days(body["last7Days"]) == [
        ("11-24", 1, 1),  # Tue: not scheduled, but done = due 1, done 1
        ("11-25", 1, 1),  # Wed
        ("11-26", 1, 1),  # Thu: the weekly habit's used day
        ("11-27", 1, 0),  # Fri: M/W/F missed
        ("11-28", 0, 0),  # Sat: nothing due (the weekly habit has no single due day)
        ("11-29", 0, 0),
        ("11-30", 1, 0),  # Mon: due, not yet done
    ]


async def test_a_half_done_day_is_not_a_completion(user_client):
    water = await make_habit(user_client, targetPerDay=8)
    await check_in(user_client, water, "2026-11-30", count=3)

    body = await dashboard(user_client)

    assert body["today"]["done"] == 0
    today = next(day for day in (await calendar(user_client, water))["days"] if day["date"] == "2026-11-30")
    assert (today["state"], today["count"]) == ("PARTIAL", 3)


async def test_archived_habits_leave_the_rates_but_stay_in_the_history(user_client):
    a, b = await two_habits(user_client)
    await user_client.patch(f"{HABITS}/{a}", json={"isArchived": True})

    board = await dashboard(user_client)
    stats = await analytics(user_client)

    assert board["activeHabits"] == 1
    assert board["today"] == {"date": "2026-11-30", "due": 1, "done": 0, "rate": 0.0}
    assert board["consistency"] == 40  # B alone
    assert stats["totalCompletions"] == 7 + 2  # A's completions are still history
    assert [row["habitId"] for row in stats["habits"]] == [b]


async def test_deleted_habits_count_nowhere(user_client):
    a, _ = await two_habits(user_client)
    await user_client.delete(f"{HABITS}/{a}")

    stats = await analytics(user_client)

    assert stats["totalCompletions"] == 2
    assert stats["byCategory"] == [{"category": "HEALTH", "completions": 2}]


async def test_the_dashboard_follows_the_users_midnight(user_client, frozen_clock):
    """20:00 UTC on 30 Nov is 01:00 on 1 Dec in Karachi: a new day, nothing done yet."""
    await two_habits(user_client)
    frozen_clock.set("2026-11-30T20:00:00Z")

    body = await dashboard(user_client)

    assert body["date"] == "2026-12-01"
    assert body["today"] == {"date": "2026-12-01", "due": 2, "done": 0, "rate": 0.0}
    assert body["bestCurrentStreak"]["length"] == 7  # today's grace: A's streak isn't broken yet


async def test_the_dashboard_supports_304(user_client):
    await two_habits(user_client)
    first = await user_client.get("/api/v1/dashboard")

    again = await user_client.get("/api/v1/dashboard", headers={"If-None-Match": first.headers["ETag"]})

    assert again.status_code == 304


# ------------------------------------------------------------ analytics


async def test_the_analytics_numbers(user_client):
    a, b = await two_habits(user_client)
    read = await make_habit(user_client, start="2026-10-01", title="Read", category="LEARNING")
    for day in ("2026-10-15", "2026-10-31", "2026-11-02", "2026-11-23", "2026-11-30"):
        await check_in(user_client, read, day)

    body = await analytics(user_client, weeks=4)

    assert body["totalCompletions"] == 7 + 2 + 5
    # This week = Monday 30 Nov only: A + Read. Last week (23-29): A 6, B 2, Read 1.
    assert body["thisWeek"]["start"] == "2026-11-30"
    assert (body["thisWeek"]["completions"], body["thisWeek"]["previousCompletions"]) == (2, 9)
    assert body["thisWeek"]["topHabit"] == {"habitId": a, "title": "A", "completions": 1}  # tie with Read: "A" < "Read"
    # November: A 7, B 2, Read 3 (2, 23, 30). October: Read 2.
    assert body["thisMonth"] == {"start": "2026-11-01", "completions": 12, "previousCompletions": 2}
    assert body["last30DaysCompletions"] == 7 + 2 + 3  # 1 Nov - 30 Nov (31 Oct is day 31)
    assert body["weeklyTrend"] == [
        {"weekStart": "2026-11-09", "completions": 0},
        {"weekStart": "2026-11-16", "completions": 0},
        {"weekStart": "2026-11-23", "completions": 9},
        {"weekStart": "2026-11-30", "completions": 2},
    ]
    assert body["byCategory"] == [
        {"category": "HEALTH", "completions": 9},
        {"category": "LEARNING", "completions": 5},
    ]
    assert body["bestCurrentStreak"]["habitId"] == a
    assert body["mostConsistentHabit"] == {"habitId": a, "title": "A", "rate": 1.0}
    assert [row["title"] for row in body["habits"]] == ["A", "B", "Read"]  # current streak 7, 2, 1
    assert body["consistency"] == (await dashboard(user_client))["consistency"]  # ONE definition


async def test_week_start_moves_the_weeks(user_client):
    """Sunday weeks: "this week" began on Sunday 29 Nov."""
    await two_habits(user_client)
    await user_client.patch("/api/v1/settings", json={"weekStart": 7})

    body = await analytics(user_client, weeks=2)

    assert body["thisWeek"]["start"] == "2026-11-29"
    assert body["thisWeek"]["completions"] == 3  # A on 29 + 30, B on 29
    assert [week["weekStart"] for week in body["weeklyTrend"]] == ["2026-11-22", "2026-11-29"]


async def test_analytics_validation_and_login(client, user_client):
    assert (await user_client.get("/api/v1/analytics", params={"weeks": 0})).status_code == 422
    assert (await user_client.get("/api/v1/analytics", params={"weeks": 53})).status_code == 422
    assert (await client.get("/api/v1/analytics")).status_code == 401
    assert (await client.get("/api/v1/dashboard")).status_code == 401


async def test_only_my_numbers(user_client, other_client):
    await two_habits(other_client)

    assert (await analytics(user_client))["totalCompletions"] == 0


# ------------------------------------------------------------ calendar


async def test_the_heatmap_states(user_client):
    """M/W/F habit from Wed 25 Nov; 2 weeks shown: 23 Nov - 6 Dec."""
    habit = await make_habit(user_client, start="2026-11-25", schedule={"kind": "WEEKDAYS", "weekdays": [1, 3, 5]})
    await check_in(user_client, habit, "2026-11-25")  # Wed: done
    await check_in(user_client, habit, "2026-11-27", status="SKIPPED")  # Fri

    body = await calendar(user_client, habit, weeks=2)

    assert (body["start"], body["end"]) == ("2026-11-23", "2026-12-06")
    assert [(day["date"][5:], day["state"]) for day in body["days"]] == [
        ("11-23", "BEFORE_START"),
        ("11-24", "BEFORE_START"),
        ("11-25", "DONE"),
        ("11-26", "NOT_DUE"),  # Thu
        ("11-27", "SKIPPED"),
        ("11-28", "NOT_DUE"),
        ("11-29", "NOT_DUE"),
        ("11-30", "PENDING"),  # Monday = today, due, not done yet
        ("12-01", "FUTURE"),
        ("12-02", "FUTURE"),
        ("12-03", "FUTURE"),
        ("12-04", "FUTURE"),
        ("12-05", "FUTURE"),
        ("12-06", "FUTURE"),
    ]
    assert body["weeks"] == [
        {"weekStart": "2026-11-23", "completions": 1},
        {"weekStart": "2026-11-30", "completions": 0},
    ]
    assert body["totalCompletions"] == 1


async def test_a_missed_day_and_a_weekly_habit(user_client):
    daily = await make_habit(user_client, start="2026-11-28")
    weekly = await make_habit(user_client, start="2026-11-23", schedule={"kind": "WEEKLY_TARGET", "timesPerWeek": 2})
    await check_in(user_client, weekly, "2026-11-24")

    daily_days = {day["date"]: day["state"] for day in (await calendar(user_client, daily, weeks=1))["days"]}
    weekly_days = [day["state"] for day in (await calendar(user_client, weekly, weeks=2))["days"][:7]]

    assert daily_days["2026-11-30"] == "PENDING"
    week_before = {day["date"]: day["state"] for day in (await calendar(user_client, daily, weeks=2))["days"]}
    assert (week_before["2026-11-28"], week_before["2026-11-29"]) == ("MISSED", "MISSED")
    assert weekly_days == ["NOT_DUE", "DONE", "NOT_DUE", "NOT_DUE", "NOT_DUE", "NOT_DUE", "NOT_DUE"]


async def test_calendar_rules(user_client, other_client):
    mine = await make_habit(user_client)
    omars = await make_habit(other_client)
    gone = await make_habit(user_client)
    await user_client.delete(f"{HABITS}/{gone}")

    assert (await user_client.get(f"{HABITS}/{omars}/calendar")).status_code == 404
    assert (await user_client.get(f"{HABITS}/{uuid.uuid4()}/calendar")).status_code == 404
    assert (await user_client.get(f"{HABITS}/{gone}/calendar")).status_code == 410
    assert (await user_client.get(f"{HABITS}/{mine}/calendar", params={"weeks": 54})).status_code == 422
    assert len((await calendar(user_client, mine))["days"]) == 35  # 5 weeks by default (iOS's heatmap)
