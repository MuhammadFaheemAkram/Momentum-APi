"""
The streak RULES (app/domain/streaks.py), one readable example per rule.
Pure Python: no database, no HTTP. Calendars are drawn as strings:

    "DDM.D"   one character per day from the start date:
              D = done   M = nothing recorded   S = skipped   p = partly done   . = not recorded either

The last character is TODAY.
"""

from datetime import date, timedelta

from app.domain.streaks import EntryFact, HabitRules, Outcome, StreakUnit, compute_stats, streaks_of, week_begin
from app.models import EntryStatus, ScheduleKind

START = date(2026, 11, 2)  # a Monday


def entries_from(pattern: str, start: date = START, target: int = 1) -> dict[date, EntryFact]:
    entries = {}
    for offset, symbol in enumerate(pattern):
        day = start + timedelta(days=offset)
        if symbol == "D":
            entries[day] = EntryFact(EntryStatus.DONE, target)
        elif symbol == "S":
            entries[day] = EntryFact(EntryStatus.SKIPPED, 0)
        elif symbol == "p":
            entries[day] = EntryFact(EntryStatus.DONE, 1)  # 1 of `target`
    return entries


def daily(target: int = 1, start: date = START) -> HabitRules:
    return HabitRules(ScheduleKind.DAILY, (), None, target, start)


def stats_for(rules: HabitRules, pattern: str, week_start: int = 1):
    today = rules.start_date + timedelta(days=len(pattern) - 1)
    return compute_stats(rules, entries_from(pattern, rules.start_date, rules.target_per_day), today, week_start)


# ------------------------------------------------------------ the basics


def test_runs_and_the_longest_run():
    assert streaks_of([Outcome.DONE, Outcome.DONE, Outcome.MISSED, Outcome.DONE]) == (1, 2)
    assert streaks_of([Outcome.DONE, Outcome.NEUTRAL, Outcome.DONE]) == (2, 2)
    assert streaks_of([]) == (0, 0)


def test_a_daily_streak():
    stats = stats_for(daily(), "DDMDDD")

    assert (stats.current, stats.longest, stats.unit) == (3, 3, StreakUnit.DAYS)


def test_todays_grace():
    """At 09:00 today isn't done yet: that's not a miss. Yesterday's streak still stands."""
    stats = stats_for(daily(), "DDD.")

    assert stats.current == 3


def test_yesterday_missed_breaks_it():
    assert stats_for(daily(), "DDD.D").current == 1
    assert stats_for(daily(), "DDDM.").current == 0


def test_a_skip_is_neutral():
    """No break, no credit (the review decision): ill on day 3."""
    stats = stats_for(daily(), "DDSDD")

    assert stats.current == 4  # not 5 (no credit), not 2 (no break)
    assert (stats.rate_done, stats.rate_total) == (4, 4)  # and not in the rate


def test_partly_done_is_not_done():
    """3 of 8 glasses is not a completed day (and it isn't today, so it's a miss)."""
    stats = stats_for(daily(target=8), "DDpD")

    assert (stats.current, stats.longest) == (1, 2)


def test_completion_rate_and_no_data_yet():
    assert stats_for(daily(), "DMDD").completion_rate == 0.75
    assert stats_for(daily(), ".").completion_rate is None  # only today, still pending


def test_the_rate_looks_at_the_last_30_days_only():
    stats = stats_for(daily(), "M" * 10 + "D" * 30)

    assert (stats.rate_done, stats.rate_total) == (30, 30)


# ------------------------------------------------------------ weekdays


def test_only_scheduled_weekdays_count():
    """Mon/Wed/Fri. The Tuesday and weekend gaps don't break anything; an extra Tuesday doesn't add."""
    rules = HabitRules(ScheduleKind.WEEKDAYS, (1, 3, 5), None, 1, START)
    #               M T W T F S S M T W
    stats = stats_for(rules, "DDD.D..D.D")

    assert stats.current == 5  # Mon, Wed, Fri, Mon, Wed
    assert stats.rate_total == 5


def test_today_not_a_weekday_means_nothing_due():
    rules = HabitRules(ScheduleKind.WEEKDAYS, (1,), None, 1, START)
    stats = stats_for(rules, "D.")  # Monday done, today is Tuesday

    assert stats.current == 1


# ------------------------------------------------------------ N times per week


def weekly(times: int, start: date = START) -> HabitRules:
    return HabitRules(ScheduleKind.WEEKLY_TARGET, (), times, 1, start)


def test_week_begin():
    thursday = date(2026, 12, 3)
    assert week_begin(thursday, 1) == date(2026, 11, 30)  # Monday
    assert week_begin(thursday, 7) == date(2026, 11, 29)  # Sunday
    assert week_begin(thursday, 4) == thursday


def test_a_weekly_streak_counts_weeks():
    #                       week 1    week 2    week 3 (today = its Monday)
    stats = stats_for(weekly(3), "DD.D..." "D.D.D.." "D")

    assert stats.unit == StreakUnit.WEEKS
    assert (stats.current, stats.longest) == (2, 2)
    assert (stats.week_done, stats.week_target) == (1, 3)  # the current week is still open


def test_a_missed_week_breaks_it():
    stats = stats_for(weekly(3), "DD....." "DDD...." "D......" "D")

    assert stats.current == 0  # week 3 had 1 of 3
    assert stats.longest == 1


def test_the_current_week_has_grace_until_it_ends():
    stats = stats_for(weekly(3), "DDD...." "D..")

    assert stats.current == 1  # week 2 isn't missed yet (1 of 3 on Wednesday)


def test_skipped_days_lower_the_weeks_target():
    """Ill for 2 days: 1 run is enough that week. Skipping the whole target: a neutral week."""
    assert stats_for(weekly(3), "SSD...." "D").current == 1
    assert stats_for(weekly(2), "SS....." "D").current == 0  # neutral: no credit
    assert stats_for(weekly(2), "DD....." "SS....." "DD....." "D").current == 2  # and no break


def test_the_first_week_never_needs_more_days_than_it_has():
    """Started on Saturday with "3x a week": the first week has only 2 days, so 2 are enough."""
    saturday = date(2026, 11, 7)
    stats = stats_for(weekly(3, start=saturday), "DD" "D")

    assert stats.current == 1


def test_the_week_start_changes_which_days_belong_together():
    """The same 6 days: one Monday-week, or split across two Sunday-weeks."""
    rules = weekly(3, start=date(2026, 11, 2))
    pattern = "....DDD" "......."  # Fri, Sat, Sun done; today = the next Sunday

    assert stats_for(rules, pattern, week_start=1).current == 1  # Mon-Sun: 3 in one week
    assert stats_for(rules, pattern, week_start=7).current == 0  # Sun-Sat: Fri+Sat, then Sun alone
