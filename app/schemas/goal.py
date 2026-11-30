"""Request / response shapes for goals (Phase 3)."""

import datetime as dt
import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import ConfigDict, Field, StringConstraints, model_validator

from app.models import GoalMode, GoalPeriod
from app.schemas.common import CamelModel

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class GoalPut(CamelModel):
    """
    Body of PUT /goals/{id}.

        {"title": "Read 12 books", "period": "MONTHLY", "targetCount": 12, "mode": "MANUAL"}
        {"title": "Gym 4x", "period": "WEEKLY", "targetCount": 4, "mode": "HABIT", "habitId": "..."}
        {"title": "5 habits a day", "period": "DAILY", "targetCount": 5, "mode": "ALL_HABITS"}
    """

    model_config = ConfigDict(extra="forbid")

    title: Title = Field(examples=["Read 12 books this month"])
    description: Description = ""
    period: GoalPeriod = Field(examples=[GoalPeriod.MONTHLY])
    target_count: int = Field(ge=1, le=100_000, examples=[12])
    mode: GoalMode = Field(default=GoalMode.MANUAL, examples=[GoalMode.MANUAL])
    habit_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def habit_only_for_habit_mode(self) -> "GoalPut":
        if self.mode == GoalMode.HABIT and self.habit_id is None:
            raise ValueError("habitId is required when mode is HABIT")
        if self.mode != GoalMode.HABIT and self.habit_id is not None:
            raise ValueError("habitId is only for mode HABIT")
        return self


class GoalProgressPut(CamelModel):
    """
    Body of PUT /goals/{id}/progress (MANUAL goals only): the count for the
    window containing `date` (default: the user's today). An absolute number,
    not "+1", so a retry is harmless. (Two offline phones both setting it is
    a real conflict: Phase 5.)
    """

    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=0, le=100_000, examples=[4])
    # `dt.date`, not `date`: a field NAMED date with the TYPE date confuses
    # Python's class body (the name would point at the field, not the type).
    date: dt.date | None = None


class GoalProgressResponse(CamelModel):
    period_start: date
    period_end: date
    count: int
    target: int
    completed: bool


class GoalResponse(CamelModel):
    id: uuid.UUID
    title: str
    description: str
    period: GoalPeriod
    target_count: int
    mode: GoalMode
    habit_id: uuid.UUID | None
    version: int
    created_at: datetime
    updated_at: datetime
    progress: GoalProgressResponse = Field(description="The CURRENT window (the user's today).")
