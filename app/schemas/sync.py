"""
GET /sync/changes (Phase 4): the change feed's shapes.

One Change = one row of mine that changed after `since`:

    {"entity": "HABIT", "version": 42, "deleted": false,
     "key": {"id": "7c9e..."}, "record": {...the stored habit...}}

    {"entity": "HABIT_ENTRY", "version": 43, "deleted": true,
     "key": {"habitId": "7c9e...", "localDate": "2026-12-01"}, "record": null}

`key` is always there (so a phone can find its local copy, even for a
deletion); `record` is the full stored row, or null for a tombstone.
Records are STORED facts only: no streaks, no goal progress (derived; the
phone computes them or asks the read endpoints).
"""

import datetime as dt
import uuid
from datetime import datetime
from typing import Literal

from pydantic import Field

from app.models import GoalMode, GoalPeriod, RoutinePeriod
from app.schemas.common import CamelModel
from app.schemas.entry import EntryResponse
from app.schemas.habit import HabitRecord
from app.schemas.settings import SettingsResponse

Entity = Literal[
    "SETTINGS",
    "HABIT",
    "HABIT_ENTRY",
    "ROUTINE",
    "ROUTINE_ITEM",
    "ROUTINE_CHECK",
    "GOAL",
    "GOAL_PROGRESS",
]


class RoutineRecord(CamelModel):
    id: uuid.UUID
    title: str
    description: str
    period: RoutinePeriod
    version: int
    created_at: datetime
    updated_at: datetime


class RoutineItemRecord(CamelModel):
    id: uuid.UUID
    routine_id: uuid.UUID
    title: str
    rank: str
    linked_habit_id: uuid.UUID | None
    version: int
    updated_at: datetime


class RoutineCheckRecord(CamelModel):
    item_id: uuid.UUID
    local_date: dt.date
    version: int
    updated_at: datetime


class GoalRecord(CamelModel):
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


class GoalProgressRecord(CamelModel):
    goal_id: uuid.UUID
    period_start: dt.date
    count: int
    version: int
    updated_at: datetime


Record = (
    SettingsResponse
    | HabitRecord
    | EntryResponse
    | RoutineRecord
    | RoutineItemRecord
    | RoutineCheckRecord
    | GoalRecord
    | GoalProgressRecord
)


class Change(CamelModel):
    entity: Entity
    version: int
    deleted: bool
    key: dict[str, str] = Field(description="The row's primary key: {id} or e.g. {habitId, localDate}.")
    record: Record | None = Field(description="The stored row; null when deleted.")


class ChangesPage(CamelModel):
    changes: list[Change] = Field(description="Oldest first (by version).")
    next_since: int = Field(description="Send this as `since` next time.")
    has_more: bool = Field(description="True: ask again right away with nextSince.")
