"""
Phase 7: "21:00 in each user's zone" (app/jobs/notifications.py,
schedule_notifications). One query per minute decides for whom the time has
come; these tests move the frozen clock to exact UTC instants.

    Karachi     UTC+5           21:00 local = 16:00Z
    Kathmandu   UTC+5:45        21:00 local = 15:15Z
    Tokyo       UTC+9           21:00 local = 12:00Z
    New York    UTC-5 / UTC-4   DST from 8 Mar 2026 (02:00 -> 03:00) to 1 Nov 2026 (02:00 -> 01:00)
"""

import uuid
from datetime import date, time

from sqlalchemy import select, update

from app.jobs.notifications import schedule_notifications
from app.models import Habit, HabitCategory, Notification, ScheduleKind, User, UserSettings
from tests.conftest import TestSessionLocal


async def make_user(time_zone: str, summary: str = "21:00", habits: int = 1, **settings) -> uuid.UUID:
    async with TestSessionLocal() as session:
        user = User(email=f"{uuid.uuid4()}@example.com", full_name="Z", hashed_password="x", is_active=settings.pop("is_active", True))
        session.add(user)
        await session.flush()
        hour, minute = map(int, summary.split(":"))
        session.add(UserSettings(user_id=user.id, time_zone=time_zone, daily_summary_time=time(hour, minute), **settings))
        for number in range(habits):
            session.add(Habit(id=uuid.uuid4(), user_id=user.id, title=f"H{number}", category=HabitCategory.HEALTH,
                              schedule_kind=ScheduleKind.DAILY, start_date=date(2026, 1, 1)))  # fmt: skip
        await session.commit()
        return user.id


async def run_at(frozen_clock, job_ctx, instant: str) -> dict:
    frozen_clock.set(instant)
    return await schedule_notifications(job_ctx)


async def scheduled(kind: str = "DAILY_SUMMARY") -> list[tuple[uuid.UUID, str]]:
    async with TestSessionLocal() as session:
        rows = await session.scalars(select(Notification).where(Notification.kind == kind).order_by(Notification.created_at))
        return [(row.user_id, row.payload["date"]) for row in rows]


async def test_the_summary_waits_for_the_users_own_21_00(frozen_clock, job_ctx):
    sara = await make_user("Asia/Karachi")

    assert (await run_at(frozen_clock, job_ctx, "2026-11-30T15:59:00Z"))["summaries"] == 0  # 20:59 in Karachi
    assert (await run_at(frozen_clock, job_ctx, "2026-11-30T16:00:00Z"))["summaries"] == 1  # 21:00
    assert (await run_at(frozen_clock, job_ctx, "2026-11-30T16:01:00Z"))["summaries"] == 0  # already there
    assert await scheduled() == [(sara, "2026-11-30")]


async def test_one_instant_means_a_different_time_everywhere(frozen_clock, job_ctx):
    karachi = await make_user("Asia/Karachi")  # 16:00Z = 21:00: due now
    kathmandu = await make_user("Asia/Kathmandu")  # 16:00Z = 21:45: due since 15:15Z
    await make_user("Europe/London")  # 16:00Z = 16:00: not yet
    await make_user("Asia/Tokyo")  # 16:00Z = 01:00 next day: yesterday's window closed at 00:00

    await run_at(frozen_clock, job_ctx, "2026-11-30T16:00:00Z")

    assert {user for user, _ in await scheduled()} == {karachi, kathmandu}


async def test_a_late_worker_still_sends_within_3_hours_but_not_later(frozen_clock, job_ctx):
    """The worker was down at 21:00. At 23:59 it's still worth sending; from 00:00 it isn't."""
    late = await make_user("Asia/Karachi")
    assert (await run_at(frozen_clock, job_ctx, "2026-11-30T18:59:00Z"))["summaries"] == 1  # 23:59 in Karachi

    await make_user("Asia/Karachi")  # another user, first seen at 00:00
    assert (await run_at(frozen_clock, job_ctx, "2026-11-30T19:00:00Z"))["summaries"] == 0  # window over

    assert await scheduled() == [(late, "2026-11-30")]


async def test_a_summary_late_at_night_still_goes_after_midnight(frozen_clock, job_ctx):
    """23:30 summary, worker back at 00:15: yesterday's summary goes now, dated yesterday."""
    owl = await make_user("Asia/Karachi", summary="23:30")

    await run_at(frozen_clock, job_ctx, "2026-11-30T19:15:00Z")  # 00:15 on 1 Dec in Karachi

    assert await scheduled() == [(owl, "2026-11-30")]


async def test_dst_spring_forward_moves_a_missing_time_forward(frozen_clock, job_ctx):
    """New York, 8 Mar 2026: 02:00 -> 03:00. A 02:30 summary doesn't exist that night; it goes at 03:00."""
    early = await make_user("America/New_York", summary="02:30")

    assert (await run_at(frozen_clock, job_ctx, "2026-03-08T06:59:00Z"))["summaries"] == 0  # 01:59 EST
    assert (await run_at(frozen_clock, job_ctx, "2026-03-08T07:00:00Z"))["summaries"] == 1  # 03:00 EDT
    assert await scheduled() == [(early, "2026-03-08")]


async def test_dst_fall_back_sends_a_repeated_time_once(frozen_clock, job_ctx):
    """New York, 1 Nov 2026: 01:30 happens twice (EDT, then EST). One summary."""
    await make_user("America/New_York", summary="01:30")

    assert (await run_at(frozen_clock, job_ctx, "2026-11-01T05:30:00Z"))["summaries"] == 1  # 01:30 EDT
    assert (await run_at(frozen_clock, job_ctx, "2026-11-01T06:30:00Z"))["summaries"] == 0  # 01:30 EST, again
    assert len(await scheduled()) == 1


async def test_who_gets_nothing(frozen_clock, job_ctx):
    await make_user("Asia/Karachi", notifications_enabled=False)
    await make_user("Asia/Karachi", daily_summary_enabled=False)
    await make_user("Asia/Karachi", is_active=False)  # closed account
    await make_user("Asia/Karachi", habits=0)  # nothing to sum up
    archived = await make_user("Asia/Karachi")
    async with TestSessionLocal() as session:
        await session.execute(update(Habit).where(Habit.user_id == archived).values(archived_at=frozen_clock.now()))
        await session.commit()

    assert (await run_at(frozen_clock, job_ctx, "2026-11-30T16:00:00Z"))["summaries"] == 0


async def test_the_nudge_at_18_00_local_and_without_a_summary_setting(frozen_clock, job_ctx):
    """The nudge only needs notifications on; it ignores dailySummaryEnabled."""
    sara = await make_user("Asia/Karachi", daily_summary_enabled=False)

    result = await run_at(frozen_clock, job_ctx, "2026-11-30T13:00:00Z")  # 18:00 in Karachi

    assert result == {"summaries": 0, "nudges": 1}
    assert await scheduled("MISSED_HABITS") == [(sara, "2026-11-30")]
