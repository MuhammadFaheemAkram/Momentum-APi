"""
Notification jobs (Phase 7), run by the arq worker (app/jobs/worker.py).

    schedule_notifications   cron, every minute: create the daily summaries and
                             nudges whose LOCAL time has come, in every zone
    dispatch                 cron, every 10 s: hand PENDING notifications out
                             as `deliver` jobs (and re-hand lost work)
    deliver                  one job per notification: still true? -> render
                             -> push -> SENT / retry later / FAILED

PER-TIME-ZONE SCHEDULING WITHOUT A JOB PER USER
-----------------------------------------------
"21:00 in each user's zone" is NOT one moment: it's 16:00 UTC for Karachi,
02:00 UTC for New York, 15:15 UTC for Kathmandu (UTC+05:45). Scheduling one
timer per user breaks every time a user moves or changes the time.

Instead ONE query, every minute, asks: "for whom has the time come?"

    now AT TIME ZONE user's zone   -> their wall clock right now (DST included)
    due = their local date + their summary time
    send if  due <= wall clock < due + 3 hours

  - The 3-hour window means a worker that was down at 21:00 still sends at
    21:40, but a summary is never sent at 04:00 the next morning.
  - DST GAP: on the spring-forward night 02:30 doesn't exist (clocks jump
    02:00 -> 03:00). At 03:00 the wall clock is past 02:30, so it's sent
    then: the gap moves it forward (the same rule as Phase 1's local_moment).
  - DST FOLD: on the fall-back night 01:30 happens twice. The second time
    finds "summary:<user>:<date>" already there (ON CONFLICT DO NOTHING):
    exactly one summary per local day, whatever the clocks do.
  - Yesterday is checked too, so a 23:30 summary still goes at 00:15.

WHAT THE PUSH SAYS IS DECIDED WHEN IT'S SENT
--------------------------------------------
The row only says "the summary for 1 Dec". `deliver` reads the data as it
is at that moment: a nudge about habits that were done meanwhile is
SKIPPED, not sent (Evently's "is it still true?").

RETRIES LIVE IN POSTGRESQL, NOT IN REDIS
----------------------------------------
arq can retry a job by itself (raise Retry), but that state lives in Redis.
A failed push here is recorded on the ROW (attempts, available_at = now +
backoff), and the dispatcher hands it out again when it's due. After
notification_max_attempts it becomes FAILED: the dead letter, kept with its
error for someone to look at. Nothing about a notification is ever only in
Redis.
"""

import logging
import random
import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.config import settings
from app.core.local_time import local_today
from app.core.push import PushError
from app.models import (
    AchievementDefinition,
    EntryStatus,
    Notification,
    NotificationKind,
    NotificationStatus,
    User,
    UserSettings,
)
from app.repositories import HabitRepository
from app.repositories.analytics_repository import AnalyticsRepository
from app.repositories.stats_repository import StatsQuery, StatsRepository
from app.schemas.habit import HabitStats

logger = logging.getLogger(__name__)

DISPATCH_BATCH = 500

# {due_time} and {extra} are filled from FIXED strings below (never user input).
SCHEDULE_SQL = """
INSERT INTO notifications (id, user_id, kind, dedupe_key, payload, status, attempts, available_at, created_at, updated_at)
SELECT gen_random_uuid(), s.user_id, CAST(:kind AS notification_kind),
       :prefix || ':' || s.user_id || ':' || d.day,
       jsonb_build_object('date', d.day),
       'PENDING', 0, :now, :now, :now
FROM user_settings s
JOIN users u ON u.id = s.user_id
CROSS JOIN LATERAL (SELECT CAST(:now AS timestamptz) AT TIME ZONE s.time_zone AS local_now) AS l
CROSS JOIN LATERAL (VALUES (CAST(l.local_now AS date)), (CAST(l.local_now AS date) - 1)) AS d(day)
CROSS JOIN LATERAL (SELECT d.day + {due_time} AS due_local) AS t
WHERE u.is_active
  AND s.notifications_enabled
  AND {extra}
  AND EXISTS (SELECT 1 FROM habits h WHERE h.user_id = s.user_id AND h.deleted_at IS NULL AND h.archived_at IS NULL)
  AND l.local_now >= t.due_local
  AND l.local_now < t.due_local + make_interval(hours => :window)
ON CONFLICT (dedupe_key) DO NOTHING
RETURNING id
"""

SUMMARY_SQL = text(SCHEDULE_SQL.format(due_time="s.daily_summary_time", extra="s.daily_summary_enabled"))
NUDGE_SQL = text(SCHEDULE_SQL.format(due_time="CAST(:local_time AS time)", extra="true"))

# Take up to N due rows (SKIP LOCKED: two dispatchers never take the same row)
# and push their available_at forward by the lease, so they aren't handed out
# again while a job works on them.
DISPATCH_SQL = text(
    """
WITH due AS (
    SELECT id FROM notifications
    WHERE status = 'PENDING' AND available_at <= :now
    ORDER BY available_at
    LIMIT :batch
    FOR UPDATE SKIP LOCKED
)
UPDATE notifications n
SET available_at = CAST(:now AS timestamptz) + make_interval(secs => :lease)
FROM due
WHERE n.id = due.id
RETURNING n.id, n.attempts
"""
)


# ================================================================ scheduling


async def schedule_notifications(ctx: dict) -> dict:
    """Cron, every minute: the summaries and nudges whose local time has come."""
    now = clock.utc_now()
    common = {"now": now, "window": settings.schedule_window_hours}
    async with ctx["sessions"]() as db:
        summaries = (
            await db.execute(SUMMARY_SQL, {**common, "kind": "DAILY_SUMMARY", "prefix": "summary"})
        ).all()
        nudges = (
            await db.execute(
                NUDGE_SQL, {**common, "kind": "MISSED_HABITS", "prefix": "nudge", "local_time": settings.nudge_local_time}
            )
        ).all()
        await db.commit()
    if summaries or nudges:
        logger.info("Scheduled %d summaries and %d nudges", len(summaries), len(nudges))
    return {"summaries": len(summaries), "nudges": len(nudges)}


async def add_achievement_notification(db: AsyncSession, user_id: uuid.UUID, code: str) -> None:
    """
    Called from the check-in's transaction when a badge unlocks: the OUTBOX row
    is committed together with the unlock, or not at all.
    """
    await db.execute(
        insert(Notification)
        .values(
            user_id=user_id,
            kind=NotificationKind.ACHIEVEMENT,
            dedupe_key=f"achievement:{user_id}:{code}",
            payload={"code": code},
            available_at=clock.utc_now(),
        )
        .on_conflict_do_nothing(index_elements=["dedupe_key"])
    )


# ================================================================ dispatching


async def dispatch(ctx: dict) -> int:
    """
    Cron, every 10 s: hand due notifications to `deliver` jobs.

    The job id contains the attempt number ("deliver:<id>:2"): arq ignores an
    enqueue whose id is already queued, so a row handed out twice for the same
    attempt still runs once, while a retry (next attempt) gets a new id.
    """
    from app.jobs.lifecycle import requeue_stale_requests  # lifecycle imports this module

    now = clock.utc_now()
    async with ctx["sessions"]() as db:
        rows = (
            await db.execute(
                DISPATCH_SQL, {"now": now, "batch": DISPATCH_BATCH, "lease": settings.notification_lease_seconds}
            )
        ).all()
        await db.commit()  # the lease is recorded BEFORE the jobs exist
    for row in rows:
        await ctx["redis"].enqueue_job("deliver", str(row.id), _job_id=f"deliver:{row.id}:{row.attempts}")
    await requeue_stale_requests(ctx)
    return len(rows)


# ================================================================ delivering


@dataclass(frozen=True)
class Message:
    title: str
    body: str


def backoff_seconds(attempt: int) -> float:
    """base x 2^(attempt - 1), plus up to 20% random jitter (so retries don't arrive all at once)."""
    delay = settings.notification_retry_base_seconds * 2 ** (attempt - 1)
    return delay * (1 + random.random() * 0.2)


async def deliver(ctx: dict, notification_id: str) -> str:
    """
    One notification: 1. decide (still true? what text?)  2. send (no DB
    connection held)  3. record. Returns what happened, for arq's log.
    """
    the_id = uuid.UUID(notification_id)

    # 1. DECIDE, in a short transaction.
    async with ctx["sessions"]() as db:
        row = await db.get(Notification, the_id, with_for_update=True)
        if row is None or row.status != NotificationStatus.PENDING:
            return "not pending"
        message = await render(db, row)
        if message is None:
            row.status = NotificationStatus.SKIPPED
            await db.commit()
            return "skipped"
        attempt = row.attempts + 1
        user_id = row.user_id
        await db.commit()

    # 2. SEND: someone else's server, maybe slow. No connection or lock held meanwhile.
    try:
        await ctx["push"].send(the_id, user_id, message.title, message.body)
        error = None
    except PushError as failure:
        error = str(failure)[:500]

    # 3. RECORD.
    async with ctx["sessions"]() as db:
        row = await db.get(Notification, the_id, with_for_update=True)
        if row is None or row.status != NotificationStatus.PENDING:
            return "not pending"
        row.attempts = attempt
        if error is None:
            row.status = NotificationStatus.SENT
            row.title, row.body = message.title, message.body
            row.sent_at = clock.utc_now()
            row.last_error = None
            outcome = "sent"
        elif attempt >= settings.notification_max_attempts:
            row.status = NotificationStatus.FAILED  # the dead letter
            row.last_error = error
            outcome = "failed"
            logger.warning("Notification %s FAILED after %d attempts: %s", the_id, attempt, error)
        else:
            row.available_at = clock.utc_now() + timedelta(seconds=backoff_seconds(attempt))
            row.last_error = error
            outcome = "retry"
        await db.commit()
    return outcome


# ================================================================ rendering


async def render(db: AsyncSession, row: Notification) -> Message | None:
    """The text, from the data as it is NOW. None = no longer true: skip it."""
    user = await db.get(User, row.user_id)
    user_settings = await db.get(UserSettings, row.user_id)
    if user is None or not user.is_active or user_settings is None or not user_settings.notifications_enabled:
        return None

    if row.kind == NotificationKind.ACHIEVEMENT:
        badge = await db.get(AchievementDefinition, row.payload["code"])
        return Message("Badge unlocked!", f"{badge.title}: {badge.description}") if badge else None

    day = date.fromisoformat(row.payload["date"])
    if row.kind == NotificationKind.DAILY_SUMMARY:
        if not user_settings.daily_summary_enabled:
            return None
        (counts,) = await AnalyticsRepository(db).day_series(user.id, day, day)
        if counts.due == 0:
            return None  # nothing was due that day: nothing to sum up
        if counts.done == counts.due:
            return Message("All done today", f"You completed all {counts.due} habits. Nice work!")
        return Message("Your day", f"{counts.done} of {counts.due} habits done today.")

    # MISSED_HABITS: only on that same local day, and only habits still open.
    today = local_today(user_settings.time_zone)
    if today != day:
        return None
    habits = await HabitRepository(db).list_for_user(user.id, archived=False)
    if not habits:
        return None
    query = StatsQuery(user_id=user.id, today=today, week_start=user_settings.week_start)
    stats = await StatsRepository(db).stats_for(query, [habit.id for habit in habits])
    open_habits = []
    for habit in habits:
        # Phase 2's own rules: due today (weekly: the week still needs it), not complete, not skipped.
        today_stats = HabitStats.of(habit, stats[habit.id], today)
        if today_stats.due_today and not today_stats.completed_today and today_stats.today_status != EntryStatus.SKIPPED:
            open_habits.append(habit.title)
    if not open_habits:
        return None
    shown = ", ".join(open_habits[:3])
    more = f" and {len(open_habits) - 3} more" if len(open_habits) > 3 else ""
    return Message("Still to do today", f"{shown}{more}")
