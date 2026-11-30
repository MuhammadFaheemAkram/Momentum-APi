"""
Period windows for goals (Phase 3): which days "this day / week / month" covers.

    window(DAILY,   Thu 3 Dec 2026, week_start=1) -> 3 Dec .. 3 Dec
    window(WEEKLY,  Thu 3 Dec 2026, week_start=1) -> Mon 30 Nov .. Sun 6 Dec
    window(WEEKLY,  Thu 3 Dec 2026, week_start=7) -> Sun 29 Nov .. Sat 5 Dec
    window(MONTHLY, Thu 3 Dec 2026, week_start=1) -> 1 Dec .. 31 Dec

All in LOCAL dates: the user's today decides which window is current.
"""

import calendar
from datetime import date, timedelta

from app.domain.streaks import week_begin
from app.models import GoalPeriod


def window(period: GoalPeriod, day: date, week_start: int) -> tuple[date, date]:
    """(first day, last day) of the window that contains `day`."""
    if period == GoalPeriod.DAILY:
        return day, day
    if period == GoalPeriod.WEEKLY:
        start = week_begin(day, week_start)
        return start, start + timedelta(days=6)
    # calendar.monthrange(year, month) -> (weekday of the 1st, number of days)
    days_in_month = calendar.monthrange(day.year, day.month)[1]
    return day.replace(day=1), day.replace(day=days_in_month)
