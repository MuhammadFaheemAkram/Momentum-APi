"""
All models in one place. Importing this package registers every table on
Base.metadata, which Alembic and the tests need.
"""

from app.models.achievement import AchievementDefinition, UserAchievement
from app.models.base import Base
from app.models.enums import EntryStatus, GoalMode, GoalPeriod, HabitCategory, RoutinePeriod, ScheduleKind
from app.models.goal import Goal, GoalProgress
from app.models.habit import Habit
from app.models.habit_entry import HabitEntry
from app.models.rate_limit import RateLimitCounter
from app.models.refresh_token import RefreshToken
from app.models.routine import Routine, RoutineCheck, RoutineItem
from app.models.user import User
from app.models.user_settings import UserSettings

__all__ = [
    "AchievementDefinition",
    "Base",
    "EntryStatus",
    "Goal",
    "GoalMode",
    "GoalPeriod",
    "GoalProgress",
    "Habit",
    "HabitCategory",
    "HabitEntry",
    "RateLimitCounter",
    "RefreshToken",
    "Routine",
    "RoutineCheck",
    "RoutineItem",
    "RoutinePeriod",
    "ScheduleKind",
    "User",
    "UserAchievement",
    "UserSettings",
]
