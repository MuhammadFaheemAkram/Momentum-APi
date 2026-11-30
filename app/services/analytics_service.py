"""
AnalyticsService (Phase 6): the read models.

    dashboard      GET /dashboard              the home screen
    analytics      GET /analytics?weeks=8      the Analytics / Insights screen
    calendar       GET /habits/{id}/calendar   one habit's heatmap and weekly bars

ONE CONSISTENCY SCORE
---------------------
The apps had three formulas (Android's dashboard: the average LIFETIME rate;
Android's analytics: 90% rate + a streak bonus; iOS: the mean of 30-day
rates). The API has one, used on both screens:

    consistency = mean of every ACTIVE habit's completion rate, x 100, rounded
                  (the rate from Phase 2: the last 30 days, or for weekly
                   habits this week + the 4 before; skips are neutral)

Habits with nothing due yet (rate null) are left out of the mean, so a habit
created this morning doesn't drag the score to 0. Each habit weighs the same,
whether it's due daily or twice a week, which is what "consistent across my
habits" means to a user (iOS's choice, made schedule-aware).

Streaks and rates come from Phase 2's ONE stats query
(app/repositories/stats_repository.py); everything else from
app/repositories/analytics_repository.py.
"""

import uuid
from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.streaks import StreakStats, week_begin
from app.models import Habit, ScheduleKind, User
from app.repositories import HabitRepository
from app.repositories.analytics_repository import AnalyticsRepository, CalendarCell, DayCount
from app.repositories.stats_repository import StatsQuery, StatsRepository
from app.schemas.analytics import (
    AnalyticsResponse,
    CalendarDay,
    CategoryTotal,
    CountHighlight,
    DashboardResponse,
    DayProgress,
    DayState,
    HabitCalendarResponse,
    HabitStreakRow,
    PeriodComparison,
    RateHighlight,
    StreakHighlight,
    WeekComparison,
    WeekTotal,
)
from app.services.common import owned_and_alive
from app.services.read_cache import ReadCache
from app.services.settings_service import SettingsService, UserCalendar

MAX_TREND_WEEKS = 52
MAX_CALENDAR_WEEKS = 53


class AnalyticsService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user
        self.analytics = AnalyticsRepository(db)
        self.cache = ReadCache(db, user)  # the routes ask it first (app/services/read_cache.py)

    # ---------------------------------------------------------------- screens

    async def dashboard(self) -> DashboardResponse:
        calendar = await self._calendar()
        habits, stats = await self._active_habits_with_stats(calendar)
        last_7_days = await self.analytics.day_series(self.user.id, calendar.today - timedelta(days=6), calendar.today)
        return DashboardResponse(
            date=calendar.today,
            time_zone=calendar.time_zone,
            today=_progress(last_7_days[-1]),
            active_habits=len(habits),
            best_current_streak=_best(habits, stats, lambda s: s.current),
            consistency=consistency_of(stats.values()),
            last_7_days=[_progress(day) for day in last_7_days],
        )

    async def analytics_for(self, weeks: int) -> AnalyticsResponse:
        calendar = await self._calendar()
        today = calendar.today
        this_week = week_begin(today, calendar.week_start)
        this_month = today.replace(day=1)
        last_month = (this_month - timedelta(days=1)).replace(day=1)
        habits, stats = await self._active_habits_with_stats(calendar)

        totals = await self.analytics.totals(self.user.id, today, this_week, this_month, last_month)
        first_week = this_week - timedelta(weeks=weeks - 1)
        trend = await self.analytics.weekly_trend(self.user.id, today, first_week, this_week)
        categories = await self.analytics.by_category(self.user.id, today)
        top = await self.analytics.top_this_week(self.user.id, today, this_week)
        last_7_days = await self.analytics.day_series(self.user.id, today - timedelta(days=6), today)

        rows = [
            HabitStreakRow(
                habit_id=habit.id,
                title=habit.title,
                current_streak=stats[habit.id].current,
                longest_streak=stats[habit.id].longest,
                unit=stats[habit.id].unit,
                completion_rate=stats[habit.id].completion_rate,
            )
            for habit in habits
        ]
        rows.sort(key=lambda row: (-row.current_streak, row.title, str(row.habit_id)))

        return AnalyticsResponse(
            as_of=today,
            consistency=consistency_of(stats.values()),
            total_completions=totals.total,
            last_30_days_completions=totals.last_30_days,
            best_current_streak=_best(habits, stats, lambda s: s.current),
            longest_streak=_best(habits, stats, lambda s: s.longest),
            most_consistent_habit=_most_consistent(habits, stats),
            this_week=WeekComparison(
                start=this_week,
                completions=totals.this_week,
                previous_completions=totals.last_week,
                top_habit=CountHighlight(habit_id=top.habit_id, title=top.title, completions=top.completions)
                if top
                else None,
            ),
            this_month=PeriodComparison(
                start=this_month, completions=totals.this_month, previous_completions=totals.last_month
            ),
            last_7_days=[_progress(day) for day in last_7_days],
            weekly_trend=[WeekTotal(week_start=start, completions=count) for start, count in trend],
            by_category=[CategoryTotal(category=category, completions=count) for category, count in categories],
            habits=rows,
        )

    async def habit_calendar(self, habit_id: uuid.UUID, weeks: int) -> HabitCalendarResponse:
        habit = owned_and_alive(await self.db.get(Habit, habit_id), self.user, "Habit")
        calendar = await self._calendar()
        start = week_begin(calendar.today, calendar.week_start) - timedelta(weeks=weeks - 1)
        end = start + timedelta(days=7 * weeks - 1)

        cells = await self.analytics.habit_calendar(habit.id, start, end)
        days = [CalendarDay(date=cell.day, state=day_state(habit, cell, calendar.today), count=cell.count) for cell in cells]
        week_totals = [
            WeekTotal(
                week_start=days[index].date,
                completions=sum(1 for day in days[index : index + 7] if day.state == DayState.DONE),
            )
            for index in range(0, len(days), 7)
        ]
        return HabitCalendarResponse(
            habit_id=habit.id,
            start=start,
            end=end,
            days=days,
            weeks=week_totals,
            total_completions=await self.analytics.habit_total(habit.id, calendar.today),
        )

    # ---------------------------------------------------------------- helpers

    async def _calendar(self) -> UserCalendar:
        return await SettingsService(self.db, self.user).calendar()

    async def _active_habits_with_stats(self, calendar: UserCalendar) -> tuple[list[Habit], dict[uuid.UUID, StreakStats]]:
        habits = await HabitRepository(self.db).list_for_user(self.user.id, archived=False)
        if not habits:
            return [], {}
        query = StatsQuery(user_id=self.user.id, today=calendar.today, week_start=calendar.week_start)
        stats = await StatsRepository(self.db).stats_for(query, [habit.id for habit in habits])
        return habits, stats


# -------------------------------------------------------------- pure helpers


def consistency_of(all_stats) -> int | None:
    """The ONE consistency score (see the module docstring)."""
    rates = [stats.completion_rate for stats in all_stats if stats.completion_rate is not None]
    if not rates:
        return None
    return round(100 * sum(rates) / len(rates))


def day_state(habit: Habit, cell: CalendarCell, today: date) -> DayState:
    """One heatmap square. The same day rules as the streaks (app/domain/streaks.py)."""
    if cell.day > today:
        return DayState.FUTURE
    if cell.day < habit.start_date:
        return DayState.BEFORE_START
    if cell.status == "SKIPPED":
        return DayState.SKIPPED
    if cell.status == "DONE":
        return DayState.DONE if cell.count >= habit.target_per_day else DayState.PARTIAL
    scheduled = habit.schedule_kind == ScheduleKind.DAILY or (
        habit.schedule_kind == ScheduleKind.WEEKDAYS and cell.day.isoweekday() in (habit.weekdays or [])
    )
    if not scheduled:
        return DayState.NOT_DUE  # includes every day of a WEEKLY_TARGET habit: no single day is due
    return DayState.PENDING if cell.day == today else DayState.MISSED


def _progress(day: DayCount) -> DayProgress:
    return DayProgress(date=day.day, due=day.due, done=day.done, rate=day.done / day.due if day.due else None)


def _best(habits: list[Habit], stats: dict, length_of) -> StreakHighlight | None:
    """The habit with the biggest length_of(stats) (ties: the title, then the id); None if all are 0."""
    candidates = [(habit, stats[habit.id]) for habit in habits if length_of(stats[habit.id]) > 0]
    if not candidates:
        return None
    habit, best = min(candidates, key=lambda pair: (-length_of(pair[1]), pair[0].title, str(pair[0].id)))
    return StreakHighlight(habit_id=habit.id, title=habit.title, length=length_of(best), unit=best.unit)


def _most_consistent(habits: list[Habit], stats: dict) -> RateHighlight | None:
    candidates = [(habit, stats[habit.id].completion_rate) for habit in habits if stats[habit.id].completion_rate is not None]
    if not candidates:
        return None
    habit, rate = min(candidates, key=lambda pair: (-pair[1], pair[0].title, str(pair[0].id)))
    return RateHighlight(habit_id=habit.id, title=habit.title, rate=rate)
