"""
Fixed lists of values, stored as PostgreSQL ENUM types.

UPPER-CASE on the wire, as in SpendWise and Evently ("HEALTH", "WEEKDAYS").
The apps map them: Android's enum names already match; iOS uses lower-case
raw values (`health`) and maps in its DTOs.

StrEnum: each member IS a string, so it compares and serializes as one.
Kotlin: `enum class HabitCategory { HEALTH, ... }`.
"""

from enum import StrEnum


class HabitCategory(StrEnum):
    """The 7 categories both apps already use (same list, same order)."""

    HEALTH = "HEALTH"
    FITNESS = "FITNESS"
    LEARNING = "LEARNING"
    PRODUCTIVITY = "PRODUCTIVITY"
    READING = "READING"
    FINANCE = "FINANCE"
    PERSONAL = "PERSONAL"


class ScheduleKind(StrEnum):
    """
    WHEN a habit is due. One definition for both apps (they disagreed):

        DAILY          every day
        WEEKDAYS       on chosen weekdays, ISO numbers 1 = Monday ... 7 = Sunday
        WEEKLY_TARGET  N times per week, on any days ("gym 3x a week")

    Android had Daily / Weekly / CustomDays and ignored "Weekly" in streaks;
    iOS treated "Weekly" as daily. WEEKLY_TARGET gives "Weekly" a real meaning
    (the review decision of 2026-11-30): its streak counts WEEKS (Phase 2).
    """

    DAILY = "DAILY"
    WEEKDAYS = "WEEKDAYS"
    WEEKLY_TARGET = "WEEKLY_TARGET"


class EntryStatus(StrEnum):
    """
    What happened on one habit day (Phase 2):

        DONE     done `count` times (a day COUNTS when count >= the habit's targetPerDay)
        SKIPPED  "not today, on purpose" (ill, travelling): a NEUTRAL day, it neither
                 breaks nor extends a streak, and it's left out of the completion rate
                 (the review decision of 2026-11-30)

    No entry at all = nothing recorded. Undo = DELETE the entry (a tombstone).
    """

    DONE = "DONE"
    SKIPPED = "SKIPPED"


class RoutinePeriod(StrEnum):
    """When a routine happens (Phase 3). Both apps use these three."""

    MORNING = "MORNING"
    EVENING = "EVENING"
    CUSTOM = "CUSTOM"


class GoalPeriod(StrEnum):
    """
    The window a goal counts in (Phase 3). A DAILY goal counts today only,
    a WEEKLY one the user's current week (weekStart), a MONTHLY one the
    calendar month. A new window simply starts at 0: no reset job.
    """

    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"


class GoalMode(StrEnum):
    """
    Where a goal's count comes from (Phase 3):

        MANUAL      the user sets it ("read 12 books this month": 4)
        HABIT       completed days of ONE habit in the window ("work out 4 times this week")
        ALL_HABITS  completed habit-days of ALL habits in the window ("complete 5 habits today")

    Both apps only had MANUAL counters that never reset. HABIT and
    ALL_HABITS are DERIVED from check-ins, like streaks: always right,
    nothing to keep in sync.
    """

    MANUAL = "MANUAL"
    HABIT = "HABIT"
    ALL_HABITS = "ALL_HABITS"


class NotificationKind(StrEnum):
    """What a push is about (Phase 7)."""

    DAILY_SUMMARY = "DAILY_SUMMARY"  # at the user's dailySummaryTime, in their zone
    MISSED_HABITS = "MISSED_HABITS"  # late afternoon: habits still due today
    ACHIEVEMENT = "ACHIEVEMENT"  # a badge was just unlocked


class NotificationStatus(StrEnum):
    """
    PENDING -> SENT, or SKIPPED (no longer true when its turn came: the nudged
    habits were done meanwhile), or FAILED after the last retry: the "dead
    letter", kept with its error for someone to look at.
    """

    PENDING = "PENDING"
    SENT = "SENT"
    SKIPPED = "SKIPPED"
    FAILED = "FAILED"


class ExportStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    READY = "READY"
    FAILED = "FAILED"
