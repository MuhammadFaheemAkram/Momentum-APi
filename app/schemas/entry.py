"""
Request / response shapes for check-ins (Phase 2).

    PUT /habits/{id}/entries/2026-12-01   {"status": "DONE", "count": 8, "note": "with lemon"}
    PUT /habits/{id}/entries/2026-12-02   {"status": "SKIPPED", "note": "flight"}

The DATE is in the URL, as "YYYY-MM-DD": a local date in the user's zone,
never an instant (app/core/local_time.py).
"""

import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import ConfigDict, Field, StringConstraints, model_validator

from app.models import EntryStatus, HabitEntry
from app.schemas.achievement import AchievementResponse
from app.schemas.common import CamelModel
from app.schemas.habit import HabitResponse


class EntryPut(CamelModel):
    """
    The whole entry for that day (PUT replaces).

    `count` for DONE: how many times (glasses of water). Left out = the
    habit's targetPerDay, so a simple "tick" counts as fully done.
    For SKIPPED it must be left out or 0.
    """

    model_config = ConfigDict(extra="forbid")

    status: EntryStatus = Field(examples=[EntryStatus.DONE])
    count: int | None = Field(default=None, ge=0, le=1000, examples=[8])
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""

    @model_validator(mode="after")
    def count_fits_the_status(self) -> "EntryPut":
        if self.status == EntryStatus.SKIPPED and self.count not in (None, 0):
            raise ValueError("A SKIPPED day has no count: leave it out")
        if self.status == EntryStatus.DONE and self.count == 0:
            raise ValueError("DONE needs a count of at least 1 (to undo, DELETE the entry)")
        return self


class EntryResponse(CamelModel):
    habit_id: uuid.UUID
    local_date: date
    status: EntryStatus
    count: int
    note: str
    version: int
    updated_at: datetime

    @classmethod
    def of(cls, entry: HabitEntry) -> "EntryResponse":
        return cls.model_validate(entry)


class CheckInResponse(CamelModel):
    """
    PUT .../entries/{date} answers with the entry AND the habit with fresh
    stats, so the app can update the streak on screen without a second request.
    Phase 3: plus the badges THIS check-in unlocked (usually none).
    """

    entry: EntryResponse
    habit: HabitResponse
    new_achievements: list[AchievementResponse] = []


class TodayResponse(CamelModel):
    """GET /today: what's due on the user's local date, in the order habits were created."""

    date: date
    time_zone: str
    habits: list[HabitResponse]
