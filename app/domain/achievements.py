"""
THE ACHIEVEMENT RULES ENGINE (Phase 3), the pure part.

A badge = a RULE KIND + a THRESHOLD, stored as a row (app/models/achievement.py).
This file knows the kinds; the database knows the badges.

    rule kind              the fact it reads                          badges using it
    TOTAL_COMPLETIONS      completed habit-days, all habits, ever     first_completion (1), completions_100 (100)
    LONGEST_DAY_STREAK     the longest day streak of any habit        streak_7 (7), streak_30 (30)
    CONSISTENCY_PERCENT    the overall 30-day completion rate, in %   consistency_master (90)

The engine computes the FACTS once (one stats query + one count, see
app/services/achievement_service.py), then asks each not-yet-unlocked badge
"are you earned?" with the function below. Adding a kind = one enum value +
one line in `fact_value`. Adding a badge = a row.

Badges are PERMANENT: undoing the check-in that unlocked one doesn't take
it back (nobody likes losing a trophy; and "earned once" is a fact).

The codes are iOS's ids (first_completion, streak_7, ...). Android's
"achievement_*" ids are mapped in its integration phase.
"""

from dataclasses import dataclass
from enum import StrEnum

# CONSISTENCY_PERCENT needs at least this many due days in the window, so
# 1 of 1 on the first day isn't "100% consistent".
MIN_DUE_FOR_CONSISTENCY = 14


class RuleKind(StrEnum):
    TOTAL_COMPLETIONS = "TOTAL_COMPLETIONS"
    LONGEST_DAY_STREAK = "LONGEST_DAY_STREAK"
    CONSISTENCY_PERCENT = "CONSISTENCY_PERCENT"


@dataclass(frozen=True)
class AchievementFacts:
    """Everything the rules look at, for one user, right now."""

    total_completions: int
    longest_day_streak: int
    consistency_done: int  # DONE periods in the 30-day windows of all habits
    consistency_total: int  # DONE + MISSED periods

    @property
    def consistency_percent(self) -> int | None:
        if self.consistency_total < MIN_DUE_FOR_CONSISTENCY:
            return None
        return (100 * self.consistency_done) // self.consistency_total


def fact_value(kind: str, facts: AchievementFacts) -> int:
    """The user's current number for a rule kind (also shown as progress: 4 of 7)."""
    if kind == RuleKind.TOTAL_COMPLETIONS:
        return facts.total_completions
    if kind == RuleKind.LONGEST_DAY_STREAK:
        return facts.longest_day_streak
    if kind == RuleKind.CONSISTENCY_PERCENT:
        return facts.consistency_percent or 0
    return 0  # an unknown kind (a newer server's row?) is never earned


def is_earned(kind: str, threshold: int, facts: AchievementFacts) -> bool:
    return fact_value(kind, facts) >= threshold


# The badges that ship with the app. The first migration of Phase 3 inserts
# a COPY of this list (migrations never import app code: this list may
# change later, and an old migration must keep doing what it did). Tests
# create their tables from the models, so conftest inserts this list.
DEFAULT_ACHIEVEMENTS = [
    {
        "code": "first_completion",
        "title": "First Step",
        "description": "Complete your first habit.",
        "icon": "figure.walk",
        "rule_kind": RuleKind.TOTAL_COMPLETIONS,
        "threshold": 1,
        "sort_order": 10,
    },
    {
        "code": "streak_7",
        "title": "One Week Wonder",
        "description": "Keep a habit going for 7 days in a row.",
        "icon": "flame.fill",
        "rule_kind": RuleKind.LONGEST_DAY_STREAK,
        "threshold": 7,
        "sort_order": 20,
    },
    {
        "code": "streak_30",
        "title": "Unstoppable",
        "description": "Keep a habit going for 30 days in a row.",
        "icon": "bolt.fill",
        "rule_kind": RuleKind.LONGEST_DAY_STREAK,
        "threshold": 30,
        "sort_order": 30,
    },
    {
        "code": "completions_100",
        "title": "Centurion",
        "description": "Complete 100 habits in total.",
        "icon": "100.circle.fill",
        "rule_kind": RuleKind.TOTAL_COMPLETIONS,
        "threshold": 100,
        "sort_order": 40,
    },
    {
        "code": "consistency_master",
        "title": "Consistency Master",
        "description": "Reach 90% consistency over the last 30 days.",
        "icon": "crown.fill",
        "rule_kind": RuleKind.CONSISTENCY_PERCENT,
        "threshold": 90,
        "sort_order": 50,
    },
]
