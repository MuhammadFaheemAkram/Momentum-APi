"""
PushService (Phase 5): POST /sync/push, the phone's offline changes coming in.

Phase 4 built the way DOWN (GET /sync/changes). This is the way UP. The
phone keeps a queue of "pending mutations" (Room/SwiftData table) while
offline, and when it's back online it sends them, oldest first:

    phone: POST /sync/push {mutations: [m1, m2, ... m30]}
           <- {results: [r1, r2, ... r30]}         one answer per mutation
    phone: GET /sync/changes?since=<last>          then pull, as in Phase 4

ONE PUSH, STEP BY STEP
----------------------
  1. Lock the user's change counter (app/core/versions.py: lock_counter).
     While we hold it, no other request of this user can save a change, so
     the rows we merge against can't move under us, and two pushes of the
     same user take turns.
  2. For each mutation, in order:
       a. CLAIM its mutationId (INSERT ... ON CONFLICT DO NOTHING into
          sync_mutations). Already there = a retry: answer with the STORED
          result, apply nothing (app/models/sync_mutation.py).
       b. Apply it inside a SAVEPOINT (begin_nested). If it's rejected
          (invalid, not found...), only ITS work is rolled back; the other
          29 still count.
       c. Store the result next to the claim.
  3. Commit ONCE: all effects and all stored results together. A crash
     before this point leaves nothing; after it, everything.

The services do the actual writing, with exactly the rules the online
endpoints use (validation, the parent locks, achievements on a check-in...).
outer_transaction() makes their save() flush instead of commit
(app/core/database.py), so step 3 is the only commit.

THE RULES PER MUTATION
----------------------
UPSERT
  - no such row yet                     create it                    APPLIED
  - a live row                          three-way merge of the sent  APPLIED / MERGED / CONFLICT
                                        fields (app/domain/merge.py)
  - a deleted row (tombstone)           DELETES WIN: the edit is     CONFLICT (DELETED)
                                        dropped
    ...except check-ins, routine ticks and goal counts, which are keyed
    by a DAY, not by an id: a NEW one (base null) on a day that was undone
    simply records that day again.
DELETE
  - habits, routines, items, goals      always applied: DELETES WIN  APPLIED
                                        (even over edits the phone
                                        never saw)
  - a check-in (an "undo")              only if the entry is still   APPLIED / CONFLICT (CHANGED_SINCE)
                                        what the phone saw (base):
                                        undoing a stale copy must not
                                        erase another device's newer
                                        check-in
  - already gone                        nothing to do                APPLIED

WHY "DELETES WIN"? Deleting a habit is deliberate and confirmed in the app;
an edit made offline to something the user then deleted elsewhere is
almost never wanted back. The other choice ("an edit brings it back")
resurrects habits the user removed. An undo is different: it's a quick
toggle, so a stale one loses.

Every answer carries the row as the server has it now (or deleted: true),
including REJECTED and CONFLICT ones, so the phone's copy always ends equal
to the server's. tests/test_convergence.py checks that property on random
offline histories of two devices.
"""

import uuid
from datetime import date
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import outer_transaction
from app.core.exceptions import AppError, BusinessRuleError, GoneError
from app.core.versions import lock_counter
from app.domain.merge import Resolver, add_increments, done_beats_skip, keep_theirs, three_way
from app.domain.periods import window
from app.models import (
    EntryStatus,
    Goal,
    GoalProgress,
    Habit,
    HabitEntry,
    Routine,
    RoutineCheck,
    RoutineItem,
    SyncMutation,
    User,
    UserSettings,
)
from app.schemas.common import CamelModel
from app.schemas.entry import EntryPut
from app.schemas.goal import GoalProgressPut, GoalPut
from app.schemas.habit import HabitPut
from app.schemas.routine import RoutineItemPut, RoutinePut
from app.schemas.settings import SettingsUpdate
from app.schemas.sync import Mutation, MutationError, MutationResult, PushResponse
from app.services.common import owned_and_alive
from app.services.entry_service import EntryService
from app.services.goal_service import GoalService
from app.services.habit_service import HabitService
from app.services.routine_service import RoutineService
from app.services.settings_service import SettingsService
from app.services.sync_service import SOURCES

SOURCE_BY_ENTITY = {source.entity: source for source in SOURCES}


# ====================================================================== keys
# The same keys the change feed sends (app/services/sync_service.py).


class NoKey(CamelModel):
    model_config = {"extra": "forbid"}


class IdKey(CamelModel):
    model_config = {"extra": "forbid"}
    id: uuid.UUID


class EntryKey(CamelModel):
    model_config = {"extra": "forbid"}
    habit_id: uuid.UUID
    local_date: date


class CheckKey(CamelModel):
    model_config = {"extra": "forbid"}
    item_id: uuid.UUID
    local_date: date


class ProgressKey(CamelModel):
    model_config = {"extra": "forbid"}
    goal_id: uuid.UUID
    period_start: date


# ================================================================== handlers
#
# One small class per entity: how to find its row, which fields can be
# merged, and which service call writes it. The merge itself is generic
# (PushService._run). Kotlin: like a sealed class hierarchy with one
# subclass per entity type.


class Handler:
    entity: str
    fields: tuple[str, ...]
    key_model: type[CamelModel]
    by_day = False  # keyed by (parent, day): a new one may revive a tombstone
    resolve: Resolver = staticmethod(keep_theirs)

    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    def parse_key(self, raw: dict) -> CamelModel:
        return self.key_model.model_validate(raw)

    async def load(self, key) -> Any:
        """The row with this key if it is MINE (tombstones too), else None."""
        raise NotImplementedError

    def record(self, row):
        return SOURCE_BY_ENTITY[self.entity].record(row)

    def current(self, row) -> dict:
        """The row's mergeable fields, as JSON values (the shapes the phone sends)."""
        everything = self.record(row).model_dump(mode="json", by_alias=True)
        return {name: everything[name] for name in self.fields}

    async def write(self, key, values: dict) -> None:
        """Create or replace with these field values (a whole row)."""
        raise NotImplementedError

    async def delete(self, key, row) -> None:
        raise NotImplementedError

    def _mine(self, row):
        return row if row is not None and row.user_id == self.user.id else None


class SettingsHandler(Handler):
    entity = "SETTINGS"
    fields = ("timeZone", "weekStart", "notificationsEnabled", "dailySummaryEnabled", "dailySummaryTime")
    key_model = NoKey

    async def load(self, key):
        return await self.db.get(UserSettings, self.user.id, populate_existing=True)

    async def write(self, key, values):
        await SettingsService(self.db, self.user).update(SettingsUpdate.model_validate(values))

    async def delete(self, key, row):
        raise BusinessRuleError("Settings can't be deleted.")


class HabitHandler(Handler):
    entity = "HABIT"
    fields = (
        "title", "description", "category", "schedule", "targetPerDay", "color", "icon",
        "reminderEnabled", "reminderTime", "startDate", "isArchived",
    )  # fmt: skip
    key_model = IdKey

    async def load(self, key):
        return self._mine(await self.db.get(Habit, key.id, populate_existing=True))

    async def write(self, key, values):
        # `schedule` is ONE field: two devices' schedules never mix into an invalid one.
        await HabitService(self.db, self.user).put(key.id, HabitPut.model_validate(values))

    async def delete(self, key, row):
        await HabitService(self.db, self.user).delete(key.id)


class HabitEntryHandler(Handler):
    entity = "HABIT_ENTRY"
    fields = ("status", "count", "note")
    key_model = EntryKey
    by_day = True
    resolve = staticmethod(done_beats_skip)

    async def load(self, key):
        return self._mine(await self.db.get(HabitEntry, (key.habit_id, key.local_date), populate_existing=True))

    async def write(self, key, values):
        status = values.get("status")
        count = values.get("count")
        if status == EntryStatus.SKIPPED:
            count = None  # a skip has no count, whatever the merge carried over
        elif not count:
            count = None  # DONE without a real count: the habit's target (as online)
        entry = EntryPut.model_validate({**values, "count": count})
        await EntryService(self.db, self.user).put(key.habit_id, key.local_date, entry)

    async def delete(self, key, row):
        await EntryService(self.db, self.user).delete(key.habit_id, key.local_date)


class RoutineHandler(Handler):
    entity = "ROUTINE"
    fields = ("title", "description", "period")
    key_model = IdKey

    async def load(self, key):
        return self._mine(await self.db.get(Routine, key.id, populate_existing=True))

    async def write(self, key, values):
        await RoutineService(self.db, self.user).put(key.id, RoutinePut.model_validate(values))

    async def delete(self, key, row):
        await RoutineService(self.db, self.user).delete(key.id)


class RoutineItemHandler(Handler):
    """
    `rank` is just another field, so reordering merges like everything else:
    two devices moving DIFFERENT items both win (each move is one row's
    rank, Phase 3); the same item moved on both: the first to sync wins.
    """

    entity = "ROUTINE_ITEM"
    fields = ("routineId", "title", "rank", "linkedHabitId")
    key_model = IdKey

    async def load(self, key):
        return self._mine(await self.db.get(RoutineItem, key.id, populate_existing=True))

    async def write(self, key, values):
        values = dict(values)
        routine_id = values.pop("routineId", None)
        if routine_id is None:
            raise BusinessRuleError(
                "A new item needs its routineId.",
                errors=[{"field": "routineId", "location": "body", "message": "Required for a new item."}],
            )
        row = await self.load(key)
        if row is not None and str(row.routine_id) != str(routine_id):
            raise BusinessRuleError("An item can't move to another routine. Delete it and create a new one.")
        item = RoutineItemPut.model_validate(values)
        await RoutineService(self.db, self.user).put_item(uuid.UUID(str(routine_id)), key.id, item)

    async def delete(self, key, row):
        await RoutineService(self.db, self.user).delete_item(row.routine_id, key.id)


class RoutineCheckHandler(Handler):
    """A tick has no fields: it exists (ticked) or not. The last change to arrive wins."""

    entity = "ROUTINE_CHECK"
    fields = ()
    key_model = CheckKey
    by_day = True

    async def load(self, key):
        return self._mine(await self.db.get(RoutineCheck, (key.item_id, key.local_date), populate_existing=True))

    async def write(self, key, values):
        if values:
            raise BusinessRuleError("A routine tick has no fields.")
        item = await self._item(key)
        await RoutineService(self.db, self.user).check(item.routine_id, item.id, key.local_date)

    async def delete(self, key, row):
        item = await self._item(key)
        await RoutineService(self.db, self.user).uncheck(item.routine_id, item.id, key.local_date)

    async def _item(self, key) -> RoutineItem:
        return owned_and_alive(await self.db.get(RoutineItem, key.item_id), self.user, "Item")


class GoalHandler(Handler):
    entity = "GOAL"
    fields = ("title", "description", "period", "targetCount", "mode", "habitId")
    key_model = IdKey

    async def load(self, key):
        return self._mine(await self.db.get(Goal, key.id, populate_existing=True))

    async def write(self, key, values):
        await GoalService(self.db, self.user).put(key.id, GoalPut.model_validate(values))

    async def delete(self, key, row):
        await GoalService(self.db, self.user).delete(key.id)


class GoalProgressHandler(Handler):
    """A manual goal's count for one window: a COUNTER, so increments add up (add_increments)."""

    entity = "GOAL_PROGRESS"
    fields = ("count",)
    key_model = ProgressKey
    by_day = True
    resolve = staticmethod(add_increments)

    async def load(self, key):
        return self._mine(await self.db.get(GoalProgress, (key.goal_id, key.period_start), populate_existing=True))

    async def write(self, key, values):
        goal = owned_and_alive(await self.db.get(Goal, key.goal_id), self.user, "Goal")
        calendar = await SettingsService(self.db, self.user).calendar()
        start, _ = window(goal.period, key.period_start, calendar.week_start)
        if start != key.period_start:
            # Otherwise the count would be stored under ANOTHER key than the phone's.
            raise BusinessRuleError(f"periodStart must be the first day of the goal's period ({start.isoformat()}).")
        progress = GoalProgressPut.model_validate({"count": values.get("count"), "date": key.period_start})
        await GoalService(self.db, self.user).set_progress(goal.id, progress)

    async def delete(self, key, row):
        raise BusinessRuleError("A goal's count can't be deleted; set it to 0.")


HANDLERS: dict[str, type[Handler]] = {
    handler.entity: handler
    for handler in (
        SettingsHandler,
        HabitHandler,
        HabitEntryHandler,
        RoutineHandler,
        RoutineItemHandler,
        RoutineCheckHandler,
        GoalHandler,
        GoalProgressHandler,
    )
}


# =================================================================== service


class Verdict:
    """What _run decided, before the row is read back for the answer."""

    def __init__(self, status: str = "APPLIED", reason: str | None = None, conflicts: list[str] | None = None):
        self.status = status
        self.reason = reason
        self.conflicts = conflicts or []


class PushService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    async def push(self, mutations: list[Mutation]) -> PushResponse:
        outer_transaction(self.db)  # services flush; we commit once (app/core/database.py)
        try:
            await lock_counter(self.db, self.user.id)
            results = [await self._handle(mutation) for mutation in mutations]
            await self.db.commit()
        except BaseException:
            await self.db.rollback()
            raise
        finally:
            outer_transaction(self.db, False)
        return PushResponse(results=results)

    # ------------------------------------------------------ exactly once

    async def _handle(self, mutation: Mutation) -> MutationResult:
        claim = (
            insert(SyncMutation)
            .values(user_id=self.user.id, mutation_id=mutation.mutation_id, result=None)
            .on_conflict_do_nothing()
            .returning(SyncMutation.mutation_id)
        )
        if (await self.db.execute(claim)).scalar() is None:
            # Seen before (a retry, or the same id twice in one push): the stored answer.
            stored = await self.db.scalar(
                select(SyncMutation.result).where(
                    SyncMutation.user_id == self.user.id, SyncMutation.mutation_id == mutation.mutation_id
                )
            )
            return MutationResult.model_validate({**stored, "replayed": True})

        result = await self._apply(mutation)
        await self.db.execute(
            update(SyncMutation)
            .where(SyncMutation.user_id == self.user.id, SyncMutation.mutation_id == mutation.mutation_id)
            .values(result=result.model_dump(mode="json", by_alias=True))
        )
        return result

    # ------------------------------------------------------ one mutation

    async def _apply(self, mutation: Mutation) -> MutationResult:
        handler = HANDLERS[mutation.entity](self.db, self.user)
        try:
            key = handler.parse_key(mutation.key)
        except (ValidationError, AppError) as error:
            return self._rejected(mutation, mutation.key, error)
        key_json = key.model_dump(mode="json", by_alias=True)

        try:
            async with self.db.begin_nested():  # a SAVEPOINT: a failure undoes only this mutation
                verdict = await self._run(handler, key, mutation)
        except GoneError:
            # Its habit / routine / goal (or the row itself) was deleted: deletes win.
            verdict = Verdict("CONFLICT", "DELETED")
        except (AppError, ValidationError) as error:
            return self._rejected(mutation, key_json, error, await handler.load(key), handler)

        return self._answer(mutation, key_json, verdict, await handler.load(key), handler)

    async def _run(self, handler: Handler, key, mutation: Mutation) -> Verdict:
        row = await handler.load(key)
        alive = row is not None and row.deleted_at is None

        if mutation.op == "DELETE":
            if not alive:
                return Verdict()  # already gone (or never synced): nothing to do
            if handler.by_day and mutation.base is not None:
                current = handler.current(row)
                if any(current.get(name) != value for name, value in mutation.base.items()):
                    return Verdict("CONFLICT", "CHANGED_SINCE")  # a stale undo
            await handler.delete(key, row)
            return Verdict()

        # UPSERT
        if not alive:
            # Only a NEW row (base null) may be created here. An EDIT (base sent)
            # needs a live row: if it's deleted, deletes win; if it doesn't exist
            # at all, its creation was dropped earlier (e.g. a check-in of a habit
            # that was deleted meanwhile), so the edit goes with it. The
            # convergence harness found this case (tests/test_convergence.py).
            # An id-keyed tombstone is never re-created: deletes win.
            if mutation.base is not None or (row is not None and not handler.by_day):
                return Verdict("CONFLICT", "DELETED")
            await handler.write(key, mutation.fields)  # a new row (or a new day over an undone one)
            return Verdict()

        merge = three_way(handler.current(row), mutation.fields, mutation.base, handler.resolve)
        await handler.write(key, merge.values)
        if merge.conflicts:
            return Verdict("CONFLICT", "FIELDS", merge.conflicts)
        return Verdict("MERGED" if merge.combined else "APPLIED")

    # ------------------------------------------------------ answers

    def _answer(self, mutation: Mutation, key_json: dict, verdict: Verdict, row, handler: Handler) -> MutationResult:
        alive = row is not None and row.deleted_at is None
        return MutationResult(
            mutation_id=mutation.mutation_id,
            status=verdict.status,
            reason=verdict.reason,
            conflicts=verdict.conflicts,
            entity=mutation.entity,
            key=key_json,
            version=row.version if row is not None else None,
            deleted=not alive,
            record=handler.record(row) if alive else None,
        )

    def _rejected(self, mutation: Mutation, key_json: dict, error, row=None, handler=None) -> MutationResult:
        if isinstance(error, ValidationError):
            details = MutationError(code="VALIDATION_ERROR", message="Some fields are invalid.", errors=_describe(error))
        else:
            details = MutationError(code=error.code, message=error.message, errors=error.errors)
        alive = row is not None and row.deleted_at is None
        return MutationResult(
            mutation_id=mutation.mutation_id,
            status="REJECTED",
            entity=mutation.entity,
            key={name: str(value) for name, value in key_json.items()},  # as sent, if it was unreadable
            version=row.version if row is not None else None,
            deleted=not alive,
            record=handler.record(row) if alive and handler is not None else None,
            error=details,
        )


def _describe(error: ValidationError) -> list[dict]:
    """Pydantic errors -> our {"field", "location", "message"} list (no input echoed)."""
    return [
        {
            "field": ".".join(str(part) for part in raw["loc"]) or None,
            "location": "body",
            "message": raw["msg"].removeprefix("Value error, "),
        }
        for raw in error.errors()
    ]
