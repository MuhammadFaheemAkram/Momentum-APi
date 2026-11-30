"""
StatsRepository: streaks, completion rates and today's progress, computed
IN POSTGRESQL, for all of a user's habits in ONE query.

The rules are defined in app/domain/streaks.py (the readable Python
reference). This query must give the same answers;
tests/test_streak_equivalence.py checks that on hundreds of random calendars.

WHY SQL AT ALL?
The Python version needs every entry of every habit loaded into the API
process (years of history = thousands of rows per habit, over the network,
on every screen). The SQL version sends the database a few hundred bytes
and gets one row per habit back. Phase 6 measures both on a million rows.

GAPS AND ISLANDS (the classic SQL pattern for "runs in a row")
---------------------------------------------------------------
Take the counted periods (NEUTRAL removed) in order and number them twice:
once over ALL of the habit's periods, once only among periods with the SAME
outcome:

    period   outcome   n (all)   n (same outcome)   n - n_same
    Mon      DONE      1         1                  0      ┐ island 0: 2 DONE
    Tue      DONE      2         2                  0      ┘
    Wed      MISSED    3         1                  2
    Thu      DONE      4         3                  1      ┐ island 1: 3 DONE
    Sat      DONE      5         4                  1      │  (Fri was NEUTRAL: removed
    Sun      DONE      6         5                  1      ┘   before numbering)

Inside a run of the same outcome both numbers go up together, so their
DIFFERENCE stays constant. A different outcome in between makes it jump.
GROUP BY that difference = one group per run ("island"). count(*) = its length.
    longest = the biggest DONE island
    current = the DONE island that contains the LAST counted period (if any)

row_number() OVER (PARTITION BY ... ORDER BY ...) is a WINDOW FUNCTION: it
numbers rows inside each group without collapsing them (unlike GROUP BY).
Kotlin: like `list.withIndex()` per `groupBy` key, but done by the database.

DATES, NOT TIMESTAMPS
generate_series(date, date, '1 day') works on plain dates (cast back with
::date), so a 23-hour DST day is still exactly one step. The same series over
TIMESTAMPTZ in a DST zone would make the lab's "86,400 seconds" mistake.
"""

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import EntryStatus
from app.domain.streaks import RATE_WINDOW_DAYS, RATE_WINDOW_EXTRA_WEEKS, StreakStats, StreakUnit, week_begin

# :today, :this_week, :week_start and :habit_ids are bound parameters (never
# pasted into the text: no SQL injection). CAST(... AS type) tells asyncpg
# each parameter's type, since PostgreSQL can't always guess it.
STATS_SQL = text(
    """
WITH h AS (
    -- The habits we want: live ones of this user (optionally only some ids).
    SELECT id, schedule_kind, weekdays, weekly_target, target_per_day, start_date
    FROM habits
    WHERE user_id = :user_id
      AND deleted_at IS NULL
      AND (CAST(:habit_ids AS uuid[]) IS NULL OR id = ANY(CAST(:habit_ids AS uuid[])))
),
counted_entries AS (
    -- Live entries between the start date and today, "complete" worked out once.
    SELECT e.habit_id, e.local_date, e.status,
           (e.status = 'DONE' AND e.count >= h.target_per_day) AS complete
    FROM habit_entries e
    JOIN h ON h.id = e.habit_id
    WHERE e.deleted_at IS NULL
      AND e.local_date BETWEEN h.start_date AND CAST(:today AS date)
),

-- ---------------------------------------------------------- DAY habits
due_days AS (
    -- One row per DUE day. isodow: 1 = Monday ... 7 = Sunday, like our weekdays.
    SELECT h.id AS habit_id, d::date AS day
    FROM h
    CROSS JOIN LATERAL generate_series(h.start_date, CAST(:today AS date), interval '1 day') AS d
    WHERE h.schedule_kind = 'DAILY'
       OR (h.schedule_kind = 'WEEKDAYS' AND CAST(extract(isodow FROM d) AS int) = ANY(h.weekdays))
),
day_periods AS (
    SELECT dd.habit_id, dd.day AS period, 'DAY' AS unit,
           CASE
               WHEN ce.status = 'SKIPPED' THEN 'NEUTRAL'
               WHEN ce.complete THEN 'DONE'
               WHEN dd.day = CAST(:today AS date) THEN 'NEUTRAL'   -- today's grace
               ELSE 'MISSED'
           END AS outcome
    FROM due_days dd
    LEFT JOIN counted_entries ce ON ce.habit_id = dd.habit_id AND ce.local_date = dd.day
),

-- ---------------------------------------------------------- WEEK habits
weeks AS (
    -- One row per week, from the start date's week to this week.
    -- The week begin of a date: subtract (isodow - week_start + 7) % 7 days.
    SELECT h.id AS habit_id, h.weekly_target, h.start_date, w::date AS week_begin
    FROM h
    CROSS JOIN LATERAL generate_series(
        h.start_date - ((CAST(extract(isodow FROM h.start_date) AS int) - CAST(:week_start AS int) + 7) % 7),
        CAST(:this_week AS date),
        interval '7 days'
    ) AS w
    WHERE h.schedule_kind = 'WEEKLY_TARGET'
),
week_counts AS (
    SELECT w.habit_id, w.week_begin,
           -- never more than the days available from the start date (date - date = days)
           least(w.weekly_target, (w.week_begin + 6) - greatest(w.start_date, w.week_begin) + 1) AS target,
           count(*) FILTER (WHERE ce.complete) AS done,
           count(*) FILTER (WHERE ce.status = 'SKIPPED') AS skipped
    FROM weeks w
    LEFT JOIN counted_entries ce
           ON ce.habit_id = w.habit_id AND ce.local_date BETWEEN w.week_begin AND w.week_begin + 6
    GROUP BY w.habit_id, w.week_begin, w.weekly_target, w.start_date
),
week_periods AS (
    SELECT habit_id, week_begin AS period, 'WEEK' AS unit, done,
           greatest(target - skipped, 0) AS effective_target,
           CASE
               WHEN done >= greatest(target - skipped, 0) AND (done > 0 OR target - skipped > 0) THEN 'DONE'
               WHEN target - skipped <= 0 THEN 'NEUTRAL'                       -- skipped the whole week
               WHEN week_begin + 6 >= CAST(:today AS date) THEN 'NEUTRAL'     -- the week's grace
               ELSE 'MISSED'
           END AS outcome
    FROM week_counts
),

-- ---------------------------------------------------------- shared: islands
periods AS (
    SELECT habit_id, period, unit, outcome FROM day_periods
    UNION ALL
    SELECT habit_id, period, unit, outcome FROM week_periods
),
numbered AS (
    -- NEUTRAL removed BEFORE numbering: it neither breaks nor extends a run.
    SELECT habit_id, period, outcome,
           row_number() OVER (PARTITION BY habit_id ORDER BY period)
         - row_number() OVER (PARTITION BY habit_id, outcome ORDER BY period) AS island
    FROM periods
    WHERE outcome <> 'NEUTRAL'
),
islands AS (
    SELECT habit_id, island, count(*) AS length, max(period) AS last_period
    FROM numbered
    WHERE outcome = 'DONE'
    GROUP BY habit_id, island
),
latest AS (
    -- The last counted period of each habit (DISTINCT ON keeps the first row per habit).
    SELECT DISTINCT ON (habit_id) habit_id, period, outcome
    FROM numbered
    ORDER BY habit_id, period DESC
),
streaks AS (
    SELECT h.id AS habit_id,
           coalesce(max(i.length), 0) AS longest,
           coalesce(max(i.length) FILTER (WHERE l.outcome = 'DONE' AND i.last_period = l.period), 0) AS current
    FROM h
    LEFT JOIN islands i ON i.habit_id = h.id
    LEFT JOIN latest l ON l.habit_id = h.id
    GROUP BY h.id
),
rates AS (
    SELECT habit_id,
           count(*) FILTER (WHERE outcome = 'DONE') AS rate_done,
           count(*) FILTER (WHERE outcome IN ('DONE', 'MISSED')) AS rate_total
    FROM periods
    WHERE (unit = 'DAY' AND period > CAST(:today AS date) - CAST(:rate_days AS int))
       OR (unit = 'WEEK' AND period >= CAST(:this_week AS date) - 7 * CAST(:rate_extra_weeks AS int))
    GROUP BY habit_id
)
SELECT h.id AS habit_id,
       h.schedule_kind,
       s.current,
       s.longest,
       coalesce(r.rate_done, 0) AS rate_done,
       coalesce(r.rate_total, 0) AS rate_total,
       t.status AS today_status,
       coalesce(t.count, 0) AS today_count,
       wp.done AS week_done,
       wp.effective_target AS week_target
FROM h
JOIN streaks s ON s.habit_id = h.id
LEFT JOIN rates r ON r.habit_id = h.id
LEFT JOIN habit_entries t
       ON t.habit_id = h.id AND t.local_date = CAST(:today AS date) AND t.deleted_at IS NULL
LEFT JOIN week_periods wp ON wp.habit_id = h.id AND wp.period = CAST(:this_week AS date)
"""
)


@dataclass(frozen=True)
class StatsQuery:
    user_id: uuid.UUID
    today: date  # the USER's local date
    week_start: int


class StatsRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def stats_for(self, query: StatsQuery, habit_ids: list[uuid.UUID] | None = None) -> dict[uuid.UUID, StreakStats]:
        """{habit id: its stats} for the user's live habits (all, or just `habit_ids`)."""
        result = await self.db.execute(
            STATS_SQL,
            {
                "user_id": query.user_id,
                "today": query.today,
                "this_week": week_begin(query.today, query.week_start),
                "week_start": query.week_start,
                "habit_ids": habit_ids,
                "rate_days": RATE_WINDOW_DAYS,
                "rate_extra_weeks": RATE_WINDOW_EXTRA_WEEKS,
            },
        )
        stats = {}
        for row in result.mappings():
            weekly = row["schedule_kind"] == "WEEKLY_TARGET"
            stats[row["habit_id"]] = StreakStats(
                unit=StreakUnit.WEEKS if weekly else StreakUnit.DAYS,
                current=row["current"],
                longest=row["longest"],
                rate_done=row["rate_done"],
                rate_total=row["rate_total"],
                today_status=EntryStatus(row["today_status"]) if row["today_status"] else None,
                today_count=row["today_count"],
                week_done=row["week_done"] if weekly else None,
                week_target=row["week_target"] if weekly else None,
            )
        return stats
