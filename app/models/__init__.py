"""
All models in one place. Importing this package registers every table on
Base.metadata, which Alembic and the tests need.
"""

from app.models.achievement import AchievementDefinition, UserAchievement
from app.models.base import Base
from app.models.change_counter import UserChangeCounter
from app.models.data_export import DataExport
from app.models.enums import (
    EntryStatus,
    ExportStatus,
    GoalMode,
    GoalPeriod,
    HabitCategory,
    NotificationKind,
    NotificationStatus,
    RoutinePeriod,
    ScheduleKind,
)
from app.models.goal import Goal, GoalProgress
from app.models.habit import Habit
from app.models.habit_entry import HabitEntry
from app.models.notification import Notification
from app.models.rate_limit import RateLimitCounter
from app.models.refresh_token import RefreshToken
from app.models.routine import Routine, RoutineCheck, RoutineItem
from app.models.sync_mutation import SyncMutation
from app.models.user import User
from app.models.user_settings import UserSettings

__all__ = [
    "AchievementDefinition",
    "Base",
    "DataExport",
    "EntryStatus",
    "ExportStatus",
    "Goal",
    "GoalMode",
    "GoalPeriod",
    "GoalProgress",
    "Habit",
    "HabitCategory",
    "HabitEntry",
    "Notification",
    "NotificationKind",
    "NotificationStatus",
    "RateLimitCounter",
    "RefreshToken",
    "Routine",
    "RoutineCheck",
    "RoutineItem",
    "RoutinePeriod",
    "ScheduleKind",
    "SyncMutation",
    "User",
    "UserAchievement",
    "UserChangeCounter",
    "UserSettings",
]

# Phase 4: the before_flush hook that stamps versions (app/core/versions.py).
# Registered here because every part of the app (API, scripts, tests) imports app.models.
from app.core.versions import register_version_hook  # noqa: E402

register_version_hook()
