"""
GET /sync/changes (Phase 4) and POST /sync/push (Phase 5): the sync shapes.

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
from typing import Any, Literal

from pydantic import ConfigDict, Field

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


# ===================================================================== push
#
# POST /sync/push (Phase 5): the phone's offline changes, in the order they
# were made. Explained in app/services/push_service.py.
#
#   {"mutations": [
#     {"mutationId": "0b7e...", "entity": "HABIT", "op": "UPSERT",
#      "key": {"id": "7c9e..."},
#      "base":   {"title": "Walk"},          <- the values BEFORE my edit
#      "fields": {"title": "Run"}},          <- the values I set (changed fields only)
#     {"mutationId": "51aa...", "entity": "HABIT_ENTRY", "op": "UPSERT",
#      "key": {"habitId": "7c9e...", "localDate": "2026-12-01"},
#      "base": null,                         <- null: I had no copy (a new row)
#      "fields": {"status": "DONE", "count": 1, "note": ""}}
#   ]}

Op = Literal["UPSERT", "DELETE"]
MutationStatus = Literal["APPLIED", "MERGED", "CONFLICT", "REJECTED"]
ConflictReason = Literal["FIELDS", "DELETED", "CHANGED_SINCE"]


class Mutation(CamelModel):
    model_config = ConfigDict(extra="forbid")

    mutation_id: uuid.UUID = Field(description="A UUID the phone made for THIS change; resend it unchanged on a retry.")
    entity: Entity
    op: Op = Field(description="UPSERT = create or change; DELETE = delete (or undo a check-in / a routine tick).")
    key: dict[str, str] = Field(default_factory=dict, description="The row's key, exactly as the change feed sends it.")
    base: dict[str, Any] | None = Field(
        default=None,
        description="The values of the changed fields BEFORE the edit (as last synced). null = a new row.",
    )
    fields: dict[str, Any] = Field(
        default_factory=dict,
        description="The new values, changed fields only (all fields for a new row). Never a version or a timestamp.",
    )


class PushRequest(CamelModel):
    model_config = ConfigDict(extra="forbid")

    mutations: list[Mutation] = Field(min_length=1, max_length=200, description="Oldest first.")


class MutationError(CamelModel):
    code: str
    message: str
    errors: list[dict] | None = None


class MutationResult(CamelModel):
    """
    What happened to one mutation, and the row as the server has it NOW, so
    the phone can replace its local copy right away:

      APPLIED   everything I sent is stored as I sent it
      MERGED    stored, combined with another device's change (e.g. two
                devices' goal increments added up); nothing of mine was lost
      CONFLICT  part or all of my change was dropped:
                  FIELDS         another device changed the same fields first (`conflicts`)
                  DELETED        the row (or its habit/routine/goal) was deleted: deletes win
                  CHANGED_SINCE  I undid a check-in that another device had changed meanwhile
      REJECTED  invalid (`error`); nothing was applied
    """

    mutation_id: uuid.UUID
    status: MutationStatus
    reason: ConflictReason | None = None
    conflicts: list[str] = Field(default_factory=list, description="Fields where the server kept its own value.")
    entity: Entity
    key: dict[str, str]
    version: int | None = Field(description="The row's version now; null if it doesn't exist.")
    deleted: bool = Field(description="True: the row doesn't exist (or is a tombstone): remove the local copy.")
    record: Record | None
    error: MutationError | None = None
    replayed: bool = Field(
        default=False,
        description="True: this mutationId was handled before; this is the STORED answer, nothing was applied again.",
    )


class PushResponse(CamelModel):
    results: list[MutationResult] = Field(description="One per mutation, in the same order.")
