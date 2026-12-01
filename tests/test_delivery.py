"""
Phase 7: from the outbox to the phone (app/jobs/notifications.py: dispatch,
deliver, render), against the fake push provider running in memory.

Sara lives in Karachi: 16:00Z is her 21:00 (the summary), 13:00Z her 18:00
(the nudge). The clock is frozen, so each test sets the instant it needs.
"""

import uuid
from datetime import timedelta

from sqlalchemy import select

from app.core.config import settings
from app.jobs.notifications import deliver, dispatch, schedule_notifications
from app.models import Notification
from tests.conftest import TestSessionLocal
from tests.test_entries import check_in, make_habit


async def rows() -> list[Notification]:
    async with TestSessionLocal() as session:
        return list(await session.scalars(select(Notification).order_by(Notification.created_at, Notification.kind)))


async def deliver_all(job_ctx) -> list[str]:
    """What the worker does every 10 s: dispatch, then run every handed-out job."""
    await dispatch(job_ctx)
    outcomes = [await deliver(job_ctx, *args) for args in job_ctx["redis"].args_of("deliver")]
    job_ctx["redis"].jobs.clear()
    return outcomes


def delivered(push_provider, badges: bool = False) -> list[tuple[str, str]]:
    """What reached the "phones". The first check-in in a test also unlocks a badge; left out unless asked."""
    return [
        (message.title, message.body)
        for message in push_provider.state.push.delivered.values()
        if badges or message.title != "Badge unlocked!"
    ]


# ------------------------------------------------------------ the happy path


async def test_the_daily_summary_reaches_the_phone_and_the_inbox(user_client, frozen_clock, job_ctx, push_provider):
    water = await make_habit(user_client, title="Drink water")
    await make_habit(user_client, title="Read")
    await check_in(user_client, water, "2026-11-30")
    frozen_clock.set("2026-11-30T16:00:00Z")  # 21:00 in Karachi

    await schedule_notifications(job_ctx)
    assert await deliver_all(job_ctx) == ["sent", "sent"]  # the check-in's badge, then the summary

    assert delivered(push_provider) == [("Your day", "1 of 2 habits done today.")]
    summary = next(row for row in await rows() if row.kind == "DAILY_SUMMARY")
    assert (summary.status, summary.attempts, summary.title) == ("SENT", 1, "Your day")
    inbox = (await user_client.get("/api/v1/notifications")).json()
    assert ("DAILY_SUMMARY", "1 of 2 habits done today.") in [(item["kind"], item["body"]) for item in inbox]


async def test_the_push_carries_the_rows_id_as_idempotency_key(user_client, frozen_clock, job_ctx, push_provider):
    """At least once: if the worker crashed after sending, the provider drops the repeat."""
    await make_habit(user_client)
    frozen_clock.set("2026-11-30T16:00:00Z")
    await schedule_notifications(job_ctx)
    await deliver_all(job_ctx)

    (row,) = await rows()
    assert list(push_provider.state.push.delivered) == [str(row.id)]


async def test_dispatch_hands_each_row_out_once_per_lease(user_client, frozen_clock, job_ctx):
    await make_habit(user_client)
    frozen_clock.set("2026-11-30T16:00:00Z")
    await schedule_notifications(job_ctx)

    assert await dispatch(job_ctx) == 1
    assert await dispatch(job_ctx) == 0  # leased: a job has it
    frozen_clock.set("2026-11-30T16:02:01Z")  # the lease (120 s) ran out and the job never finished
    assert await dispatch(job_ctx) == 1  # handed out again...
    assert len(job_ctx["redis"].args_of("deliver")) == 1  # ...but the same job id: arq ignores the repeat


# ------------------------------------------------------------ "is it still true?"


async def test_a_nudge_lists_only_what_is_still_open(user_client, frozen_clock, job_ctx, push_provider):
    water = await make_habit(user_client, title="Drink water")
    await make_habit(user_client, title="Read")
    await make_habit(user_client, title="Stretch")
    skipped = await make_habit(user_client, title="Run")
    await check_in(user_client, water, "2026-11-30")
    await check_in(user_client, skipped, "2026-11-30", status="SKIPPED")
    frozen_clock.set("2026-11-30T13:00:00Z")  # 18:00 in Karachi

    await schedule_notifications(job_ctx)
    await deliver_all(job_ctx)

    assert delivered(push_provider) == [("Still to do today", "Read, Stretch")]


async def test_a_nudge_about_habits_done_meanwhile_is_skipped(user_client, frozen_clock, job_ctx, push_provider):
    habit = await make_habit(user_client)
    frozen_clock.set("2026-11-30T13:00:00Z")
    await schedule_notifications(job_ctx)  # scheduled at 18:00...

    await check_in(user_client, habit, "2026-11-30")  # ...done at 18:00:30, before the worker got to it
    outcomes = await deliver_all(job_ctx)

    assert sorted(outcomes) == ["sent", "skipped"]  # the badge goes; the nudge doesn't
    assert delivered(push_provider) == []
    nudge = next(row for row in await rows() if row.kind == "MISSED_HABITS")
    assert nudge.status == "SKIPPED"
    assert [item["kind"] for item in (await user_client.get("/api/v1/notifications")).json()] == ["ACHIEVEMENT"]


async def test_turning_notifications_off_skips_what_is_queued(user_client, frozen_clock, job_ctx, push_provider):
    await make_habit(user_client)
    frozen_clock.set("2026-11-30T16:00:00Z")
    await schedule_notifications(job_ctx)

    await user_client.patch("/api/v1/settings", json={"notificationsEnabled": False})

    assert await deliver_all(job_ctx) == ["skipped"]


async def test_a_badge_push_is_written_in_the_check_ins_transaction(user_client, job_ctx, push_provider):
    """The first check-in unlocks first_completion: the outbox row commits WITH the unlock."""
    habit = await make_habit(user_client)

    response = await check_in(user_client, habit, "2026-11-30")

    assert [badge["code"] for badge in response.json()["newAchievements"]] == ["first_completion"]
    (row,) = await rows()
    assert (row.kind, row.status, row.payload) == ("ACHIEVEMENT", "PENDING", {"code": "first_completion"})
    assert await deliver_all(job_ctx) == ["sent"]
    assert delivered(push_provider, badges=True) == [("Badge unlocked!", "First Step: Complete your first habit.")]


# ------------------------------------------------------------ failures


async def test_a_failed_push_is_retried_later_with_backoff(user_client, frozen_clock, job_ctx, push_provider):
    await make_habit(user_client)
    frozen_clock.set("2026-11-30T16:00:00Z")
    await schedule_notifications(job_ctx)
    push_provider.state.push.failure_rate = 1.0  # the provider is down

    assert await deliver_all(job_ctx) == ["retry"]

    (row,) = await rows()
    assert (row.status, row.attempts) == ("PENDING", 1)
    assert "503" in row.last_error
    wait = (row.available_at - frozen_clock.now()).total_seconds()
    assert settings.notification_retry_base_seconds <= wait <= settings.notification_retry_base_seconds * 1.2
    assert await dispatch(job_ctx) == 0  # not before its time


async def test_after_the_last_attempt_it_is_a_dead_letter(user_client, frozen_clock, job_ctx, push_provider):
    await make_habit(user_client)
    frozen_clock.set("2026-11-30T16:00:00Z")
    await schedule_notifications(job_ctx)
    push_provider.state.push.failure_rate = 1.0

    outcomes = []
    for _ in range(settings.notification_max_attempts):
        outcomes += await deliver_all(job_ctx)
        frozen_clock.set((frozen_clock.now() + timedelta(hours=2)).isoformat())  # past any backoff

    assert outcomes == ["retry"] * (settings.notification_max_attempts - 1) + ["failed"]
    (row,) = await rows()
    assert (row.status, row.attempts) == ("FAILED", settings.notification_max_attempts)
    assert await deliver_all(job_ctx) == []  # never handed out again


async def test_the_provider_recovering_ends_the_retries(user_client, frozen_clock, job_ctx, push_provider):
    await make_habit(user_client)
    frozen_clock.set("2026-11-30T16:00:00Z")
    await schedule_notifications(job_ctx)
    push_provider.state.push.failure_rate = 1.0
    await deliver_all(job_ctx)

    push_provider.state.push.failure_rate = 0.0
    frozen_clock.set("2026-11-30T17:00:00Z")

    assert await deliver_all(job_ctx) == ["sent"]
    assert (await rows())[0].attempts == 2


async def test_deliver_is_safe_to_run_twice(user_client, frozen_clock, job_ctx, push_provider):
    await make_habit(user_client)
    frozen_clock.set("2026-11-30T16:00:00Z")
    await schedule_notifications(job_ctx)
    (row,) = await rows()

    assert await deliver(job_ctx, str(row.id)) == "sent"
    assert await deliver(job_ctx, str(row.id)) == "not pending"
    assert await deliver(job_ctx, str(uuid.uuid4())) == "not pending"
    assert push_provider.state.push.requests == 1


async def test_the_inbox_is_mine_and_newest_first(user_client, other_client, frozen_clock, job_ctx):
    await make_habit(user_client)
    await make_habit(other_client)
    frozen_clock.set("2026-11-30T13:00:00Z")  # Sara's 18:00 nudge
    await schedule_notifications(job_ctx)
    await deliver_all(job_ctx)
    frozen_clock.set("2026-11-30T16:00:00Z")  # Sara's 21:00 summary
    await schedule_notifications(job_ctx)
    await deliver_all(job_ctx)

    inbox = (await user_client.get("/api/v1/notifications")).json()

    assert [item["kind"] for item in inbox] == ["DAILY_SUMMARY", "MISSED_HABITS"]
    assert (await other_client.get("/api/v1/notifications")).json() == []  # Omar's 18:00 UTC hasn't come
    assert (await user_client.get("/api/v1/notifications", params={"limit": 0})).status_code == 422
