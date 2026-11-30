"""
Goals (Phase 3): "do X times per day / week / month".

    goals           "Read 12 books this month" (MONTHLY, target 12, MANUAL)
                    "Work out 4 times this week" (WEEKLY, target 4, HABIT -> the Gym habit)
    goal_progress   MANUAL goals only: (goal, period_start) -> count

COUNTED IN PERIOD WINDOWS: NO RESET JOB
---------------------------------------
Both apps store `currentCount` on the goal, and nothing ever sets it back
to 0 when the week ends. The obvious fix, "a job at midnight that resets
all weekly goals", is fragile: midnight WHERE (users live in every zone)?
What if the job didn't run? What about a phone that was offline over the
weekend?

Instead, progress belongs to a WINDOW: the row for "the week starting
30 Nov" is a different row from "the week starting 7 Dec". When a new week
begins, its row doesn't exist yet, so the count is 0. Nothing to reset,
and last week's number is still there for history.

HABIT and ALL_HABITS goals store no count at all: it's counted from
check-ins on read (app/services/goal_service.py), like streaks.
"""

import uuid
from datetime import date

from sqlalchemy import CheckConstraint, Date, Enum, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, SyncColumnsMixin, TimestampMixin
from app.models.enums import GoalMode, GoalPeriod


class Goal(SyncColumnsMixin, TimestampMixin, Base):
    __tablename__ = "goals"

    __table_args__ = (
        CheckConstraint("target_count BETWEEN 1 AND 100000", name="target_count_range"),
        # A habit exactly when the mode is HABIT. Both sides are plain
        # booleans (never NULL), so the NULL trap from habits can't happen.
        CheckConstraint("(mode = 'HABIT') = (habit_id IS NOT NULL)", name="habit_matches_mode"),
        Index("ix_goals_user_id_version", "user_id", "version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)  # from the client
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(500), default="", server_default="")
    period: Mapped[GoalPeriod] = mapped_column(Enum(GoalPeriod, name="goal_period"))
    target_count: Mapped[int] = mapped_column(Integer)
    mode: Mapped[GoalMode] = mapped_column(Enum(GoalMode, name="goal_mode"))
    # CASCADE, not SET NULL: SET NULL would break the CHECK above. (Habits are
    # only really deleted together with their user; normally a tombstone.)
    habit_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("habits.id", ondelete="CASCADE"))


class GoalProgress(SyncColumnsMixin, TimestampMixin, Base):
    """A MANUAL goal's count in one window. The key IS the window."""

    __tablename__ = "goal_progress"

    __table_args__ = (
        CheckConstraint("count BETWEEN 0 AND 100000", name="count_range"),
        Index("ix_goal_progress_user_id_version", "user_id", "version"),
    )

    goal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("goals.id", ondelete="CASCADE"), primary_key=True)
    period_start: Mapped[date] = mapped_column(Date, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    count: Mapped[int] = mapped_column(Integer)
