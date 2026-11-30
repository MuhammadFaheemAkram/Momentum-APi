"""
All models in one place. Importing this package registers every table on
Base.metadata, which Alembic and the tests need.
"""

from app.models.base import Base
from app.models.enums import EntryStatus, HabitCategory, ScheduleKind
from app.models.habit import Habit
from app.models.habit_entry import HabitEntry
from app.models.rate_limit import RateLimitCounter
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.models.user_settings import UserSettings

__all__ = [
    "Base",
    "EntryStatus",
    "Habit",
    "HabitEntry",
    "HabitCategory",
    "RateLimitCounter",
    "RefreshToken",
    "ScheduleKind",
    "User",
    "UserSettings",
]
