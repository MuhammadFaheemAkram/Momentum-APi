"""
Read models (Phase 6): GET /dashboard, GET /analytics, GET /habits/{id}/calendar.

Each shape follows a screen that exists in the apps today (surveyed from
their code); the numbers are defined ONCE here instead of differently in
each app (docs/PHASE_6_SUMMARY.md lists what changed for each app).
"""

import datetime as dt
import uuid
from enum import StrEnum

from pydantic import Field

from app.domain.streaks import StreakUnit
from app.models import HabitCategory
from app.schemas.common import CamelModel


class DayProgress(CamelModel):
    """One day of the bar charts: how many habits were due and how many were done."""

    date: dt.date
    due: int
    done: int
    rate: float | None = Field(description="done / due (0-1); null when nothing was due.")


class HabitRef(CamelModel):
    habit_id: uuid.UUID
    title: str


class StreakHighlight(HabitRef):
    length: int
    unit: StreakUnit


class RateHighlight(HabitRef):
    rate: float


class CountHighlight(HabitRef):
    completions: int


class DashboardResponse(CamelModel):
    date: dt.date = Field(description="The user's local date.")
    time_zone: str
    today: DayProgress = Field(description="Active habits due today (skips don't count) and how many are done.")
    active_habits: int = Field(description="Live, not archived.")
    best_current_streak: StreakHighlight | None
    consistency: int | None = Field(
        description="0-100: the mean of every active habit's 30-day completion rate (weekly habits: 5 weeks). "
        "null when no habit has had anything due yet."
    )
    last_7_days: list[DayProgress] = Field(description="Oldest first, ending today.")


class PeriodComparison(CamelModel):
    start: dt.date
    completions: int
    previous_completions: int


class WeekComparison(PeriodComparison):
    top_habit: CountHighlight | None = Field(description="The most completions this week.")


class WeekTotal(CamelModel):
    week_start: dt.date
    completions: int


class CategoryTotal(CamelModel):
    category: HabitCategory
    completions: int


class HabitStreakRow(HabitRef):
    current_streak: int
    longest_streak: int
    unit: StreakUnit
    completion_rate: float | None


class AnalyticsResponse(CamelModel):
    as_of: dt.date
    consistency: int | None = Field(description="Exactly the dashboard's consistency.")
    total_completions: int = Field(description="All time, archived habits included.")
    last_30_days_completions: int
    best_current_streak: StreakHighlight | None
    longest_streak: StreakHighlight | None = Field(description="The longest run any active habit ever had.")
    most_consistent_habit: RateHighlight | None = Field(description="The highest 30-day rate (ties: the title).")
    this_week: WeekComparison
    this_month: PeriodComparison
    last_7_days: list[DayProgress]
    weekly_trend: list[WeekTotal] = Field(description="Completions per week, oldest first, ending this week.")
    by_category: list[CategoryTotal] = Field(description="All time; categories without completions are left out.")
    habits: list[HabitStreakRow] = Field(description="Active habits, longest current streak first.")


class DayState(StrEnum):
    DONE = "DONE"  # complete: count >= targetPerDay
    PARTIAL = "PARTIAL"  # DONE but below the target (2 of 8 glasses)
    SKIPPED = "SKIPPED"
    MISSED = "MISSED"  # due, nothing complete, and the day is over
    PENDING = "PENDING"  # today, due, not complete yet (today's grace)
    NOT_DUE = "NOT_DUE"  # not a scheduled day (or a weekly habit's free day)
    BEFORE_START = "BEFORE_START"
    FUTURE = "FUTURE"  # after the user's today


class CalendarDay(CamelModel):
    date: dt.date
    state: DayState
    count: int


class HabitCalendarResponse(CamelModel):
    habit_id: uuid.UUID
    start: dt.date = Field(description="The first day of the first week shown (the user's week start).")
    end: dt.date = Field(description="The last day of this week (days after today are FUTURE).")
    days: list[CalendarDay] = Field(description="Oldest first, whole weeks: 7 per row of the heatmap.")
    weeks: list[WeekTotal] = Field(description="Completions per week (the 'Completions by week' bars).")
    total_completions: int = Field(description="All time.")
