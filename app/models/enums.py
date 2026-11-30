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
