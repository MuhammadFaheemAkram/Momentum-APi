"""
Small checks every service of synced data needs (Phase 3 collected them here).
"""

from datetime import date

from app.core.exceptions import BusinessRuleError, GoneError, IdTakenError, NotFoundError
from app.core.local_time import local_today
from app.models import Habit, User

# The first time zone to reach each new day (UTC+14). Phase 2's rule: a day
# may be recorded once it has begun SOMEWHERE (app/services/entry_service.py).
EARLIEST_ZONE = "Pacific/Kiritimati"
EARLIEST_DAY = date(2000, 1, 1)


def owned_and_alive(row, user: User, what: str):
    """
    404 if it doesn't exist or isn't this user's (we never confirm someone
    else's row exists); 410 if it was deleted (a tombstone).
    """
    if row is None or row.user_id != user.id:
        raise NotFoundError(f"{what} not found.")
    if row.deleted_at is not None:
        raise GoneError(f"This {what.lower()} was deleted.")
    return row


def check_id_is_mine(row, user: User) -> None:
    """A client id that already belongs to another account: 409 ID_TAKEN (Phase 1)."""
    if row.user_id != user.id:
        raise IdTakenError("This id is already in use. Generate a new UUID.")


def check_recordable_day(day: date) -> None:
    """A day that has begun somewhere on Earth, and not before 2000."""
    if day < EARLIEST_DAY:
        raise BusinessRuleError(f"Dates before {EARLIEST_DAY.isoformat()} can't be recorded.")
    if day > local_today(EARLIEST_ZONE):
        raise BusinessRuleError(f"{day.isoformat()} hasn't started anywhere yet. Record it on the day itself.")


def check_linked_habit(habit: Habit | None, user: User, field: str) -> None:
    """A link to a habit must point at one of MY live habits (422, not 404: the URL was fine)."""
    if habit is None or habit.user_id != user.id or habit.deleted_at is not None:
        raise BusinessRuleError(
            "That habit doesn't exist.", errors=[{"field": field, "location": "body", "message": "Unknown habit."}]
        )
