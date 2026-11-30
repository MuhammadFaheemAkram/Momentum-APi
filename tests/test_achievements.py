"""
Achievements (Phase 3): rules as data, unlocked inside the check-in's
transaction, exactly once, and backfilled for badges added later.
Default clock: 2026-11-30 12:00 UTC (30 Nov in Sara's Karachi).
"""

import asyncio
from datetime import date, timedelta

from sqlalchemy import delete, insert, select

from app.models import AchievementDefinition, UserAchievement
from app.services.achievement_service import AchievementService, backfill
from tests.conftest import TestSessionLocal
from tests.test_entries import check_in, make_habit

ACHIEVEMENTS = "/api/v1/achievements"


def days_back(count: int, last: date = date(2026, 11, 30)) -> list[str]:
    """`count` consecutive ISO dates ending on `last`, oldest first."""
    return [(last - timedelta(days=offset)).isoformat() for offset in reversed(range(count))]


async def test_the_list_starts_locked_with_progress(user_client):
    badges = (await user_client.get(ACHIEVEMENTS)).json()

    assert [badge["code"] for badge in badges] == [
        "first_completion",
        "streak_7",
        "streak_30",
        "completions_100",
        "consistency_master",
    ]
    assert all(not badge["unlocked"] and badge["progress"] == 0 for badge in badges)


async def test_the_first_check_in_unlocks_first_step_once(user_client):
    habit = await make_habit(user_client)

    first = (await check_in(user_client, habit, "2026-11-29")).json()
    second = (await check_in(user_client, habit, "2026-11-30")).json()

    assert [badge["code"] for badge in first["newAchievements"]] == ["first_completion"]
    assert first["newAchievements"][0]["unlocked"] is True
    assert second["newAchievements"] == []


async def test_a_skip_or_a_partial_day_unlocks_nothing(user_client):
    habit = await make_habit(user_client, targetPerDay=8)

    skipped = await user_client.put(f"/api/v1/habits/{habit}/entries/2026-11-29", json={"status": "SKIPPED"})
    partial = await check_in(user_client, habit, "2026-11-30", count=3)

    assert skipped.json()["newAchievements"] == partial.json()["newAchievements"] == []


async def test_the_seventh_day_unlocks_the_streak_badge(user_client):
    habit = await make_habit(user_client)
    responses = [(await check_in(user_client, habit, day)).json() for day in days_back(7)]

    unlocked_per_day = [[badge["code"] for badge in r["newAchievements"]] for r in responses]
    assert unlocked_per_day == [["first_completion"], [], [], [], [], [], ["streak_7"]]
    streak = next(b for b in (await user_client.get(ACHIEVEMENTS)).json() if b["code"] == "streak_30")
    assert streak["progress"] == 7  # 7 of 30


async def test_undo_doesnt_take_a_badge_back(user_client):
    habit = await make_habit(user_client)
    await check_in(user_client, habit, "2026-11-30")

    await user_client.delete(f"/api/v1/habits/{habit}/entries/2026-11-30")

    first = (await user_client.get(ACHIEVEMENTS)).json()[0]
    assert (first["unlocked"], first["progress"]) == (True, 0)


async def test_consistency_needs_enough_days(user_client):
    """14 of 14 due days done = 100%, which also passes 90%. 13 days isn't enough data."""
    habit = await make_habit(user_client, start="2026-11-17")  # 14 days up to 30 Nov
    responses = [(await check_in(user_client, habit, day)).json() for day in days_back(14)]

    codes = [badge["code"] for r in responses for badge in r["newAchievements"]]
    assert codes == ["first_completion", "streak_7", "consistency_master"]
    assert "consistency_master" in [b["code"] for b in responses[-1]["newAchievements"]]  # only on day 14


async def test_two_check_ins_at_once_unlock_the_badge_exactly_once(user_client, monkeypatch):
    """
    Two DIFFERENT habits (two different habit locks: they don't take turns)
    ticked at the same moment. Both engines see "first_completion" locked and
    earned, and both INSERT it. ON CONFLICT DO NOTHING lets exactly one
    response report it, and neither check-in fails.

    FORCED: a 0.2 s pause inside the engine (after reading the locked badges)
    makes both requests decide before either commits. Without ON CONFLICT
    DO NOTHING, the second check-in fails with a 409.
    """
    original = AchievementService.facts

    async def slow_facts(self, calendar):
        facts = await original(self, calendar)
        await asyncio.sleep(0.2)
        return facts

    monkeypatch.setattr(AchievementService, "facts", slow_facts)
    water = await make_habit(user_client, title="Water")
    read = await make_habit(user_client, title="Read")

    responses = await asyncio.gather(
        check_in(user_client, water, "2026-11-30"), check_in(user_client, read, "2026-11-30")
    )

    assert [r.status_code for r in responses] == [201, 201]
    reported = [badge["code"] for r in responses for badge in r.json()["newAchievements"]]
    assert reported == ["first_completion"]
    async with TestSessionLocal() as session:
        assert len((await session.scalars(select(UserAchievement))).all()) == 1


async def test_backfill_gives_a_new_badge_to_people_who_already_earned_it(user_client, other_client):
    """
    A badge added after launch ("3 days in a row"): its row appears (in real
    life, through a migration), and the backfill unlocks it for everyone whose
    history already qualifies, without waiting for their next check-in.
    """
    sara_habit = await make_habit(user_client)
    for day in days_back(4):
        await check_in(user_client, sara_habit, day)
    omar_habit = await make_habit(other_client)
    await check_in(other_client, omar_habit, "2026-11-30")  # only 1 day

    new_badge = {
        "code": "streak_3",
        "title": "Warming Up",
        "description": "3 days in a row.",
        "icon": "flame",
        "rule_kind": "LONGEST_DAY_STREAK",
        "threshold": 3,
        "sort_order": 15,
    }
    async with TestSessionLocal() as session:
        await session.execute(insert(AchievementDefinition).values(**new_badge))
        await session.commit()
    try:
        first_run = await backfill(TestSessionLocal, batch_size=1)  # batch of 1: the paging is used
        second_run = await backfill(TestSessionLocal)

        sara = {b["code"]: b["unlocked"] for b in (await user_client.get(ACHIEVEMENTS)).json()}
        omar = {b["code"]: b["unlocked"] for b in (await other_client.get(ACHIEVEMENTS)).json()}
        assert (first_run, second_run) == (1, 0)  # only Sara earned it; a second run does nothing
        assert sara["streak_3"] is True and omar["streak_3"] is False
    finally:
        # Definitions are global (not emptied after each test): remove ours.
        async with TestSessionLocal() as session:
            await session.execute(delete(AchievementDefinition).where(AchievementDefinition.code == "streak_3"))
            await session.commit()


async def test_needs_login(client):
    assert (await client.get(ACHIEVEMENTS)).status_code == 401
