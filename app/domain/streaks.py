"""
STREAKS: the rules, written as plain Python. This is the REFERENCE.

The API computes streaks in SQL (app/repositories/stats_repository.py): one
query for all of a user's habits, next to the data. SQL is hard to read and
easy to get subtly wrong, so this file says the same thing in the simplest
Python possible, and tests/test_streak_equivalence.py feeds both hundreds of
random calendars (Hypothesis) and demands identical answers.

THE RULES (decided at the plan review, 2026-11-30)
--------------------------------------------------
A habit's history is a list of PERIODS. Each period has one OUTCOME:

    DONE      the habit was done enough
    MISSED    it wasn't
    NEUTRAL   it doesn't count either way

DAILY and WEEKDAYS habits: one period per DUE DAY, from start_date to today.
    - WEEKDAYS: only the chosen weekdays are due (an extra Tuesday run is
      nice, but it neither helps nor hurts a Mon/Wed/Fri streak)
    - DONE     an entry DONE with count >= targetPerDay
    - NEUTRAL  an entry SKIPPED; or TODAY, while it isn't done yet (today's
               GRACE: at 09:00 you haven't "missed" today's run)
    - MISSED   anything else (no entry, or DONE but not enough: 3 of 8 glasses)

WEEKLY_TARGET habits ("3x a week"): one period per WEEK (weeks begin on the
user's weekStart), and the streak counts WEEKS.
    - a week's target = timesPerWeek, but never more than the days available
      (a habit started on Saturday can't need 3 days in its first week)
    - every SKIPPED day lowers that week's target by one (ill for two days:
      1 more run is enough)
    - DONE     done days >= the target (and something was done, or the target was > 0)
    - NEUTRAL  target 0 and nothing done (skipped the whole week); or the
               CURRENT week, while it isn't met yet (the week's grace)
    - MISSED   anything else

THE STREAKS, from the outcomes with every NEUTRAL period removed:
    longest  the longest run of DONE in a row
    current  the run of DONE at the END (0 if the last counted period is MISSED)

COMPLETION RATE: DONE / (DONE + MISSED) over the last 30 days (day habits)
or the current week + the 4 before it (weekly habits). None until something
was due: "no data yet" isn't 0%.

Android analogy: a pure function in the domain layer, unit-tested without
Room, while the DAO does the heavy lifting.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from app.models import EntryStatus, ScheduleKind

RATE_WINDOW_DAYS = 30
RATE_WINDOW_EXTRA_WEEKS = 4


class Outcome(StrEnum):
    DONE = "DONE"
    MISSED = "MISSED"
    NEUTRAL = "NEUTRAL"


class StreakUnit(StrEnum):
    DAYS = "DAYS"
    WEEKS = "WEEKS"


@dataclass(frozen=True)
class HabitRules:
    """What the streak rules need to know about a habit."""

    kind: ScheduleKind
    weekdays: tuple[int, ...]  # ISO, for WEEKDAYS
    weekly_target: int | None  # for WEEKLY_TARGET
    target_per_day: int
    start_date: date


@dataclass(frozen=True)
class EntryFact:
    status: EntryStatus
    count: int


@dataclass(frozen=True)
class StreakStats:
    unit: StreakUnit
    current: int
    longest: int
    rate_done: int  # DONE periods in the rate window
    rate_total: int  # DONE + MISSED periods in the rate window
    today_status: EntryStatus | None
    today_count: int
    week_done: int | None  # WEEKLY_TARGET only: the current week
    week_target: int | None

    @property
    def completion_rate(self) -> float | None:
        if self.rate_total == 0:
            return None
        return round(self.rate_done / self.rate_total, 4)


def week_begin(day: date, week_start: int) -> date:
    """
    The first day of `day`'s week. week_start is ISO (1 = Monday, 7 = Sunday).
        week_begin(Thursday 3 Dec 2026, week_start=1) -> Monday 30 Nov
        week_begin(Thursday 3 Dec 2026, week_start=7) -> Sunday 29 Nov
    """
    return day - timedelta(days=(day.isoweekday() - week_start) % 7)


def _is_complete(fact: EntryFact | None, target_per_day: int) -> bool:
    return fact is not None and fact.status == EntryStatus.DONE and fact.count >= target_per_day


def day_periods(rules: HabitRules, entries: dict[date, EntryFact], today: date) -> list[tuple[date, Outcome]]:
    """One (day, outcome) per DUE day, oldest first."""
    periods = []
    day = rules.start_date
    while day <= today:
        if rules.kind == ScheduleKind.DAILY or day.isoweekday() in rules.weekdays:
            fact = entries.get(day)
            if fact is not None and fact.status == EntryStatus.SKIPPED:
                outcome = Outcome.NEUTRAL
            elif _is_complete(fact, rules.target_per_day):
                outcome = Outcome.DONE
            elif day == today:
                outcome = Outcome.NEUTRAL  # today's grace
            else:
                outcome = Outcome.MISSED
            periods.append((day, outcome))
        day += timedelta(days=1)
    return periods


@dataclass(frozen=True)
class WeekTally:
    begin: date
    done: int
    target: int  # after skips; never below 0
    outcome: Outcome


def week_tallies(
    rules: HabitRules, entries: dict[date, EntryFact], today: date, week_start: int
) -> list[WeekTally]:
    """One tally per week, from start_date's week to today's week, oldest first."""
    tallies = []
    this_week = week_begin(today, week_start)
    begin = week_begin(rules.start_date, week_start)
    while begin <= this_week:
        end = begin + timedelta(days=6)
        first_day = max(rules.start_date, begin)
        available = (end - first_day).days + 1
        target = min(rules.weekly_target or 1, available)

        done = 0
        skipped = 0
        for day, fact in entries.items():
            # Only days from the start date up to today count (an entry dated
            # "tomorrow" by a phone in a zone further east waits its turn).
            if begin <= day <= end and rules.start_date <= day <= today:
                if _is_complete(fact, rules.target_per_day):
                    done += 1
                elif fact.status == EntryStatus.SKIPPED:
                    skipped += 1

        effective = max(target - skipped, 0)
        if done >= effective and (done > 0 or effective > 0):
            outcome = Outcome.DONE
        elif effective == 0:
            outcome = Outcome.NEUTRAL  # skipped the whole week (nothing done, nothing owed)
        elif end >= today:
            outcome = Outcome.NEUTRAL  # the current week is still running
        else:
            outcome = Outcome.MISSED
        tallies.append(WeekTally(begin=begin, done=done, target=effective, outcome=outcome))
        begin += timedelta(days=7)
    return tallies


def streaks_of(outcomes: list[Outcome]) -> tuple[int, int]:
    """(current, longest) from outcomes in time order. NEUTRAL periods are simply skipped."""
    current = 0
    longest = 0
    for outcome in outcomes:
        if outcome == Outcome.DONE:
            current += 1
            longest = max(longest, current)
        elif outcome == Outcome.MISSED:
            current = 0
    return current, longest


def compute_stats(rules: HabitRules, entries: dict[date, EntryFact], today: date, week_start: int) -> StreakStats:
    """Everything the API shows about a habit's progress, as of `today` (the user's local date)."""
    today_fact = entries.get(today)
    today_status = today_fact.status if today_fact else None
    today_count = today_fact.count if today_fact else 0

    if rules.kind == ScheduleKind.WEEKLY_TARGET:
        tallies = week_tallies(rules, entries, today, week_start)
        current, longest = streaks_of([tally.outcome for tally in tallies])
        window_start = week_begin(today, week_start) - timedelta(weeks=RATE_WINDOW_EXTRA_WEEKS)
        in_window = [tally.outcome for tally in tallies if tally.begin >= window_start]
        this_week = tallies[-1] if tallies and tallies[-1].begin == week_begin(today, week_start) else None
        return StreakStats(
            unit=StreakUnit.WEEKS,
            current=current,
            longest=longest,
            rate_done=in_window.count(Outcome.DONE),
            rate_total=in_window.count(Outcome.DONE) + in_window.count(Outcome.MISSED),
            today_status=today_status,
            today_count=today_count,
            week_done=this_week.done if this_week else None,
            week_target=this_week.target if this_week else None,
        )

    periods = day_periods(rules, entries, today)
    current, longest = streaks_of([outcome for _, outcome in periods])
    window_start = today - timedelta(days=RATE_WINDOW_DAYS - 1)
    in_window = [outcome for day, outcome in periods if day >= window_start]
    return StreakStats(
        unit=StreakUnit.DAYS,
        current=current,
        longest=longest,
        rate_done=in_window.count(Outcome.DONE),
        rate_total=in_window.count(Outcome.DONE) + in_window.count(Outcome.MISSED),
        today_status=today_status,
        today_count=today_count,
        week_done=None,
        week_target=None,
    )
