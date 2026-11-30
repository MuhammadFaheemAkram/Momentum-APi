"""
AnalyticsRepository (Phase 6): the numbers behind the Dashboard, Analytics
and habit-calendar screens, computed IN POSTGRESQL on every read
("compute on read"). Phase 6 measures this against a cache and against
rollup tables (docs/PHASE_6_SUMMARY.md); this file is the baseline and the
source of truth either way.

TWO KINDS OF NUMBERS, TWO RULES FOR ARCHIVED HABITS
---------------------------------------------------
  RATES ("8 of 10 due were done")    ACTIVE habits only: an archived habit
                                     is paused, it is never "due".
  COUNTS ("312 completions")          every habit that isn't deleted,
                                     archived ones too: it's your history.
Deleted habits (tombstones) count nowhere.

"DONE" everywhere = Phase 2's "complete": a DONE entry with
count >= targetPerDay. A half-done day (2 of 8 glasses) is not a completion.

WHAT IS "DUE" ON A DAY?
  DAILY            every day from the start date
  WEEKDAYS         its weekdays (a completion on another day is a bonus:
                   it counts as due AND done that day)
  WEEKLY_TARGET    no single day is due ("any 3 days"): a day counts only
                   when it was completed (due 1, done 1). The week-level
                   rule lives in the streaks (app/domain/streaks.py).
  SKIPPED          a neutral day: not due (Phase 2's rule)
So done <= due always holds, and done / due is a real rate.

CALENDARS WITH generate_series
------------------------------
A day with NO check-ins has no row in habit_entries, yet a chart needs it
("0 of 3"). generate_series(:from, :to, '1 day') makes one row per day, and
LEFT JOIN keeps the empty ones. (Kotlin: like building
`(from..to).map { day -> counts[day] ?: 0 }`, but in the database.)
"""

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Per DAY, over all ACTIVE habits: how many were due, how many done.
DAY_SERIES_SQL = text(
    """
WITH h AS (
    SELECT id, schedule_kind, weekdays, target_per_day, start_date
    FROM habits
    WHERE user_id = :user_id AND deleted_at IS NULL AND archived_at IS NULL
),
days AS (
    SELECT d::date AS day
    FROM generate_series(CAST(:start AS date), CAST(:end AS date), interval '1 day') AS d
),
cells AS (
    -- One row per (day, habit that had started by then).
    SELECT days.day,
           (h.schedule_kind = 'DAILY'
            OR (h.schedule_kind = 'WEEKDAYS' AND CAST(extract(isodow FROM days.day) AS int) = ANY(h.weekdays))
           ) AS scheduled,
           e.status,
           coalesce(e.status = 'DONE' AND e.count >= h.target_per_day, false) AS complete
    FROM days
    JOIN h ON h.start_date <= days.day
    LEFT JOIN habit_entries e
           ON e.habit_id = h.id AND e.local_date = days.day AND e.deleted_at IS NULL
)
SELECT days.day,
       count(c.day) FILTER (WHERE c.complete) AS done,
       count(c.day) FILTER (
           WHERE (c.scheduled AND c.status IS DISTINCT FROM 'SKIPPED') OR (NOT c.scheduled AND c.complete)
       ) AS due
FROM days
LEFT JOIN cells c ON c.day = days.day
GROUP BY days.day
ORDER BY days.day
"""
)

# Completions (history: archived habits included) with what the charts group by.
COMPLETIONS_CTE = """
WITH done AS (
    SELECT e.local_date, h.id AS habit_id, h.title, h.category
    FROM habit_entries e
    JOIN habits h ON h.id = e.habit_id
    WHERE h.user_id = :user_id
      AND h.deleted_at IS NULL
      AND e.deleted_at IS NULL
      AND e.status = 'DONE' AND e.count >= h.target_per_day
      AND e.local_date <= CAST(:today AS date)
)
"""

# Every count the Analytics screen needs, in ONE pass over the user's completions.
TOTALS_SQL = text(
    COMPLETIONS_CTE
    + """
SELECT count(*) AS total,
       count(*) FILTER (WHERE local_date >= CAST(:this_week AS date)) AS this_week,
       count(*) FILTER (WHERE local_date >= CAST(:this_week AS date) - 7
                          AND local_date <  CAST(:this_week AS date)) AS last_week,
       count(*) FILTER (WHERE local_date >= CAST(:this_month AS date)) AS this_month,
       count(*) FILTER (WHERE local_date >= CAST(:last_month AS date)
                          AND local_date <  CAST(:this_month AS date)) AS last_month,
       count(*) FILTER (WHERE local_date > CAST(:today AS date) - 30) AS last_30_days
FROM done
"""
)

# Completions per week for the trend chart: weeks without any still appear (0).
WEEKLY_TREND_SQL = text(
    COMPLETIONS_CTE
    + """
SELECT w::date AS week_start, count(done.local_date) AS completions
FROM generate_series(CAST(:first_week AS date), CAST(:this_week AS date), interval '7 days') AS w
LEFT JOIN done ON done.local_date >= w::date AND done.local_date < w::date + 7
GROUP BY w
ORDER BY w
"""
)

BY_CATEGORY_SQL = text(
    COMPLETIONS_CTE
    + """
SELECT category, count(*) AS completions
FROM done
GROUP BY category
ORDER BY completions DESC, category
"""
)

# The habit with the most completions this week (ties: the title, then the id, so it's stable).
TOP_THIS_WEEK_SQL = text(
    COMPLETIONS_CTE
    + """
SELECT habit_id, title, count(*) AS completions
FROM done
WHERE local_date >= CAST(:this_week AS date)
GROUP BY habit_id, title
ORDER BY completions DESC, title, habit_id
LIMIT 1
"""
)

# One habit, day by day: the heatmap.
HABIT_CALENDAR_SQL = text(
    """
SELECT d::date AS day, e.status, e.count
FROM generate_series(CAST(:start AS date), CAST(:end AS date), interval '1 day') AS d
LEFT JOIN habit_entries e
       ON e.habit_id = :habit_id AND e.local_date = d::date AND e.deleted_at IS NULL
ORDER BY d
"""
)

HABIT_TOTAL_SQL = text(
    """
SELECT count(*)
FROM habit_entries e
JOIN habits h ON h.id = e.habit_id
WHERE e.habit_id = :habit_id AND e.deleted_at IS NULL
  AND e.status = 'DONE' AND e.count >= h.target_per_day
  AND e.local_date <= CAST(:today AS date)
"""
)


@dataclass(frozen=True)
class DayCount:
    day: date
    due: int
    done: int


@dataclass(frozen=True)
class Totals:
    total: int
    this_week: int
    last_week: int
    this_month: int
    last_month: int
    last_30_days: int


@dataclass(frozen=True)
class CalendarCell:
    day: date
    status: str | None  # DONE / SKIPPED / None (nothing recorded)
    count: int


class AnalyticsRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def day_series(self, user_id: uuid.UUID, start: date, end: date) -> list[DayCount]:
        result = await self.db.execute(DAY_SERIES_SQL, {"user_id": user_id, "start": start, "end": end})
        return [DayCount(row.day, row.due, row.done) for row in result]

    async def totals(self, user_id: uuid.UUID, today: date, this_week: date, this_month: date, last_month: date) -> Totals:
        params = {
            "user_id": user_id,
            "today": today,
            "this_week": this_week,
            "this_month": this_month,
            "last_month": last_month,
        }
        row = (await self.db.execute(TOTALS_SQL, params)).one()
        return Totals(row.total, row.this_week, row.last_week, row.this_month, row.last_month, row.last_30_days)

    async def weekly_trend(self, user_id: uuid.UUID, today: date, first_week: date, this_week: date) -> list[tuple[date, int]]:
        params = {"user_id": user_id, "today": today, "first_week": first_week, "this_week": this_week}
        return [(row.week_start, row.completions) for row in await self.db.execute(WEEKLY_TREND_SQL, params)]

    async def by_category(self, user_id: uuid.UUID, today: date) -> list[tuple[str, int]]:
        result = await self.db.execute(BY_CATEGORY_SQL, {"user_id": user_id, "today": today})
        return [(row.category, row.completions) for row in result]

    async def top_this_week(self, user_id: uuid.UUID, today: date, this_week: date):
        params = {"user_id": user_id, "today": today, "this_week": this_week}
        return (await self.db.execute(TOP_THIS_WEEK_SQL, params)).first()

    async def habit_calendar(self, habit_id: uuid.UUID, start: date, end: date) -> list[CalendarCell]:
        result = await self.db.execute(HABIT_CALENDAR_SQL, {"habit_id": habit_id, "start": start, "end": end})
        return [CalendarCell(row.day, row.status, row.count or 0) for row in result]

    async def habit_total(self, habit_id: uuid.UUID, today: date) -> int:
        return await self.db.scalar(HABIT_TOTAL_SQL, {"habit_id": habit_id, "today": today})
