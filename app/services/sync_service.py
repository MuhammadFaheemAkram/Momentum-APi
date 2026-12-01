"""
SyncService (Phase 4): GET /sync/changes?since=<version>&limit=

"Everything of mine that changed after version `since`, oldest first",
across all 8 synced tables, tombstones included.

    phone: GET /sync/changes?since=0         a new device: everything (a "bootstrap")
           <- 500 changes, nextSince=512, hasMore=true
    phone: GET /sync/changes?since=512       the next page
           <- 37 changes, nextSince=549, hasMore=false   -> up to date; remember 549
    later: GET /sync/changes?since=549       only what changed since

WHY THIS IS SAFE: versions come from the per-user counter (app/core/versions.py),
handed out in commit order. Whatever version a phone has seen, nothing
with a smaller version can still appear later.

HOW A PAGE IS BUILT
  1. ONE SNAPSHOT for the whole request: REPEATABLE READ. Nine queries
     (the counter + 8 tables) all see the database as of the same moment.
     Under the default READ COMMITTED each query would see the latest
     commits, so the counter could already include a change that the
     table queries ran too early to see; nextSince would then skip it.
  2. From EACH table: `version > since ORDER BY version LIMIT limit + 1`,
     using its (user_id, version) index.
  3. Merge, sort by version, keep the first `limit`. One extra row anywhere
     = hasMore. (Why limit + 1 per table: one table alone may have more
     than a page.)
  4. nextSince = the last version in the page, or, when nothing is left,
     the counter itself (the phone is fully up to date even if the newest
     numbers belonged to rolled-back transactions).

BOOTSTRAP (since=0) skips tombstones: a device that never had a row
doesn't need to hear it was deleted.

A `since` ABOVE the counter means the phone remembers versions this server
never gave out (a database restored from a backup, Phase 8). The answer is
409 SYNC_RESET_REQUIRED: "throw your sync state away and bootstrap again".
Phase 7: so does a `since` BELOW the purge horizon (tombstones it might not
have seen were deleted for good: app/jobs/lifecycle.py).
"""

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError
from app.core.versions import current_version
from app.models import Goal, GoalProgress, Habit, HabitEntry, Routine, RoutineCheck, RoutineItem, User, UserSettings
from app.schemas.entry import EntryResponse
from app.schemas.habit import HabitRecord
from app.schemas.settings import SettingsResponse
from app.schemas.sync import (
    Change,
    ChangesPage,
    GoalProgressRecord,
    GoalRecord,
    RoutineCheckRecord,
    RoutineItemRecord,
    RoutineRecord,
)


class SyncResetRequiredError(ConflictError):
    code = "SYNC_RESET_REQUIRED"


@dataclass(frozen=True)
class Source:
    """One synced table, as the feed sees it."""

    entity: str
    model: type
    key: Callable[[object], dict[str, str]]
    record: Callable[[object], object]


SOURCES = [
    Source("SETTINGS", UserSettings, lambda row: {}, SettingsResponse.model_validate),
    Source("HABIT", Habit, lambda row: {"id": str(row.id)}, HabitRecord.of),
    Source(
        "HABIT_ENTRY",
        HabitEntry,
        lambda row: {"habitId": str(row.habit_id), "localDate": row.local_date.isoformat()},
        EntryResponse.of,
    ),
    Source("ROUTINE", Routine, lambda row: {"id": str(row.id)}, RoutineRecord.model_validate),
    Source("ROUTINE_ITEM", RoutineItem, lambda row: {"id": str(row.id)}, RoutineItemRecord.model_validate),
    Source(
        "ROUTINE_CHECK",
        RoutineCheck,
        lambda row: {"itemId": str(row.item_id), "localDate": row.local_date.isoformat()},
        RoutineCheckRecord.model_validate,
    ),
    Source("GOAL", Goal, lambda row: {"id": str(row.id)}, GoalRecord.model_validate),
    Source(
        "GOAL_PROGRESS",
        GoalProgress,
        lambda row: {"goalId": str(row.goal_id), "periodStart": row.period_start.isoformat()},
        GoalProgressRecord.model_validate,
    ),
]


class SyncService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    async def changes(self, since: int, limit: int, bootstrap: bool = False) -> ChangesPage:
        # End the transaction the login check opened (READ COMMITTED), then
        # start a REPEATABLE READ one: SET TRANSACTION must be its first statement.
        await self.db.commit()
        await self.db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))

        counter = await current_version(self.db, self.user.id)
        if since > counter:
            raise SyncResetRequiredError(
                f"`since` ({since}) is ahead of this server ({counter}). Discard the local sync state and start from 0."
            )
        # Phase 7: deletions up to purged_version were PURGED (app/jobs/lifecycle.py).
        # A phone that last synced before one of them can't learn about it any
        # more: it must start over instead of silently keeping deleted rows.
        purged = await self.db.scalar(
            text("SELECT purged_version FROM user_change_counters WHERE user_id = :user_id"), {"user_id": self.user.id}
        )
        # Phase 8 fix: NOT for the next pages of a bootstrap. A device that
        # started at 0 after the purge can't hold any of the purged rows, yet
        # its cursor (the last version of page 1) can be below the horizon:
        # without this, page 2 answered 409 and the device restarted at 0,
        # forever. Found while planning the restore drill (docs/PHASE_8_SUMMARY.md).
        if since > 0 and not bootstrap and purged and since < purged:
            raise SyncResetRequiredError(
                f"Deletions after version {since} have been purged. Discard the local sync state and start from 0."
            )

        found: list[tuple[int, Source, object]] = []
        for source in SOURCES:
            model = source.model
            statement = (
                select(model)
                .where(model.user_id == self.user.id, model.version > since)
                .order_by(model.version)
                .limit(limit + 1)
            )
            if since == 0:
                statement = statement.where(model.deleted_at.is_(None))  # bootstrap: no tombstones
            for row in await self.db.scalars(statement):
                found.append((row.version, source, row))

        found.sort(key=lambda item: item[0])
        page = found[:limit]
        has_more = len(found) > limit
        changes = [
            Change(
                entity=source.entity,
                version=version,
                deleted=row.deleted_at is not None,
                key=source.key(row),
                record=None if row.deleted_at is not None else source.record(row),
            )
            for version, source, row in page
        ]
        await self.db.rollback()  # read-only: nothing to commit; ends the snapshot

        if has_more:
            next_since = page[-1][0]
        else:
            next_since = counter
        return ChangesPage(changes=changes, next_since=next_since, has_more=has_more)
