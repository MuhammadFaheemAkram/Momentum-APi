"""Request / response shapes for routines (Phase 3)."""

import datetime as dt
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, ConfigDict, Field, StringConstraints

from app.domain.ranks import MAX_RANK_LENGTH, is_valid_rank
from app.models import RoutinePeriod
from app.schemas.common import CamelModel

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


def check_rank(value: str) -> str:
    if not is_valid_rank(value):
        raise ValueError(f"A rank uses 0-9, A-Z, a-z (at most {MAX_RANK_LENGTH}) and doesn't end in 0")
    return value


Rank = Annotated[str, AfterValidator(check_rank)]


class RoutinePut(CamelModel):
    """Body of PUT /routines/{id}: the routine itself (items have their own URLs)."""

    model_config = ConfigDict(extra="forbid")

    title: Title = Field(examples=["Morning Routine"])
    description: Description = ""
    period: RoutinePeriod = Field(examples=[RoutinePeriod.MORNING])


class RoutineItemPut(CamelModel):
    """
    Body of PUT /routines/{id}/items/{itemId}.

    `rank` is the item's place (app/domain/ranks.py). Phones send one they
    computed offline. Left out: a NEW item goes to the end; an existing item
    keeps its place (to move it, send a rank or use POST .../move).
    """

    model_config = ConfigDict(extra="forbid")

    title: Title = Field(examples=["Make the bed"])
    rank: Rank | None = Field(default=None, examples=["V"])
    linked_habit_id: uuid.UUID | None = None


class RoutineItemMove(CamelModel):
    """Body of POST .../move: put the item right after another one (null = first)."""

    model_config = ConfigDict(extra="forbid")

    after_item_id: uuid.UUID | None


class RoutineItemResponse(CamelModel):
    id: uuid.UUID
    title: str
    rank: str
    linked_habit_id: uuid.UUID | None
    version: int
    checked_today: bool


class RoutineTodayResponse(CamelModel):
    date: dt.date  # dt.date: a field named `date` would hide the type `date`
    checked: int
    total: int


class RoutineResponse(CamelModel):
    id: uuid.UUID
    title: str
    description: str
    period: RoutinePeriod
    version: int
    created_at: datetime
    updated_at: datetime
    items: list[RoutineItemResponse] = Field(description="In order (by rank, then id).")
    today: RoutineTodayResponse
