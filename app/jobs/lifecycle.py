"""
Data lifecycle jobs (Phase 7), run by the arq worker (app/jobs/worker.py).

    build_export            one user's data as a JSON file, written row by row
    delete_account          everything of one user, in small batches
    purge                   cron, nightly: old tombstones, handled sync
                            mutations, old notifications, expired exports
    requeue_stale_requests  called by the dispatcher: exports and deletions
                            whose job got lost (app/core/queue.py)

STREAMING THE EXPORT
--------------------
A power user has 12,000+ check-ins. Loading them all, building one big dict
and json.dumps-ing it needs all of it in memory at once, per export. Here
rows come from a SERVER-SIDE CURSOR (stream_scalars + yield_per: PostgreSQL
sends 1,000 at a time) and each is written to the file at once, so memory
stays flat whatever the history. The download streams the file back the
same way (FileResponse reads it in chunks). Written to a temporary name
and renamed at the end: nobody ever downloads half a file.

DELETING AN ACCOUNT IN BATCHES
------------------------------
One `DELETE FROM users WHERE id = ...` with ON DELETE CASCADE would work,
as ONE transaction touching every row of the user: long locks, a big burst
of WAL, and if it fails at row 11,000 it all rolls back. Instead each table
is emptied 2,000 rows at a time, each batch its own short transaction,
children before parents, and the user row last. A crash half-way leaves a
smaller account that the next run finishes (the job is safe to re-run).

PURGING TOMBSTONES WITHOUT BREAKING SYNC
----------------------------------------
Tombstones exist so devices learn about deletions (Phase 1). Kept forever,
they only grow. After tombstone_retention_days they're deleted for good,
and the user's counter remembers the highest version purged
(`purged_version`). A phone that last synced BEFORE that version might have
missed one of those deletions, so the change feed answers it with 409
SYNC_RESET_REQUIRED (start over from 0) instead of silently diverging.

A tombstone that something still points at is kept: a deleted habit whose
check-ins still exist, a routine with items. Deleting it would make the
database change those child rows (CASCADE) without new versions, behind
every phone's back.
"""

import asyncio
import json
import logging
import os
import uuid
from datetime import timedelta

from sqlalchemy import select, text

from app.core import clock
from app.core.config import settings
from app.core.exports import export_path
from app.models import AchievementDefinition, DataExport, ExportStatus, User, UserAchievement, UserSettings
from app.services.sync_service import SOURCES

logger = logging.getLogger(__name__)

BATCH = 2_000
STALE_AFTER = timedelta(minutes=1)
RUNNING_TOO_LONG = timedelta(minutes=15)

# JSON keys of the export, per change-feed entity (settings is one object, not a list).
EXPORT_KEYS = {
    "HABIT": "habits",
    "HABIT_ENTRY": "habitEntries",
    "ROUTINE": "routines",
    "ROUTINE_ITEM": "routineItems",
    "ROUTINE_CHECK": "routineChecks",
    "GOAL": "goals",
    "GOAL_PROGRESS": "goalProgress",
}


# ================================================================ export


async def build_export(ctx: dict, export_id: str) -> str:
    the_id = uuid.UUID(export_id)
    async with ctx["sessions"]() as db:
        export = await db.get(DataExport, the_id, with_for_update=True)
        if export is None or export.status != ExportStatus.PENDING:
            return "not pending"
        export.status = ExportStatus.RUNNING
        user_id = export.user_id
        await db.commit()

    try:
        size = await write_export(ctx["sessions"], user_id, the_id)
    except asyncio.CancelledError:
        # The worker is shutting down (Phase 8). CancelledError is NOT an
        # Exception (it's a BaseException), so the branch below never saw it
        # and the export stayed RUNNING: arq's retry then found it "not
        # pending" and it waited 15 minutes for requeue_stale_requests.
        # Put it back to PENDING so the retry starts it again. shield(): this
        # task is being cancelled, and the reset must still reach the database.
        export_path(the_id).with_suffix(".partial").unlink(missing_ok=True)
        await asyncio.shield(_back_to_pending(ctx["sessions"], the_id))
        raise
    except Exception as error:  # noqa: BLE001 - any failure is recorded on the row, then re-raised for arq's log
        async with ctx["sessions"]() as db:
            export = await db.get(DataExport, the_id)
            export.status, export.error = ExportStatus.FAILED, f"{type(error).__name__}: {error}"[:500]
            export.finished_at = clock.utc_now()
            await db.commit()
        raise

    async with ctx["sessions"]() as db:
        export = await db.get(DataExport, the_id)
        now = clock.utc_now()
        export.status = ExportStatus.READY
        export.file_name = export_path(the_id).name
        export.size_bytes = size
        export.finished_at = now
        export.expires_at = now + timedelta(hours=settings.export_ttl_hours)
        await db.commit()
    return "ready"


async def _back_to_pending(sessions, export_id: uuid.UUID) -> None:
    async with sessions() as db:
        await db.execute(
            text("UPDATE data_exports SET status = 'PENDING' WHERE id = :id AND status = 'RUNNING'"), {"id": export_id}
        )
        await db.commit()


async def write_export(sessions, user_id: uuid.UUID, export_id: uuid.UUID) -> int:
    """Write the file row by row (see the module docstring). Returns its size in bytes."""
    final = export_path(export_id)
    final.parent.mkdir(parents=True, exist_ok=True)
    partial = final.with_suffix(".partial")

    async with sessions() as db:
        user = await db.get(User, user_id)
        user_settings = await db.get(UserSettings, user_id)
        # Plain file writes: local disk, short and fast. (To S3 you'd stream with an async client.)
        with open(partial, "w", encoding="utf-8") as out:
            header = {
                "format": "momentum-export/1",
                "exportedAt": clock.utc_now().isoformat(),
                "user": {"id": str(user.id), "email": user.email, "fullName": user.full_name},
            }
            out.write(json.dumps(header)[:-1])  # the header object, left open for the next keys
            settings_record = SOURCES[0].record(user_settings).model_dump_json(by_alias=True)
            out.write(f', "settings": {settings_record}')

            for source in SOURCES[1:]:
                out.write(f', "{EXPORT_KEYS[source.entity]}": [')
                model = source.model
                rows = await db.stream_scalars(
                    select(model)
                    .where(model.user_id == user_id, model.deleted_at.is_(None))
                    .order_by(model.version)
                    .execution_options(yield_per=1000)  # a server-side cursor, 1,000 rows per round trip
                )
                first = True
                async for row in rows:
                    out.write(("" if first else ",") + source.record(row).model_dump_json(by_alias=True))
                    first = False
                out.write("]")

            badges = await db.execute(
                select(UserAchievement.code, AchievementDefinition.title, UserAchievement.unlocked_at)
                .join(AchievementDefinition, AchievementDefinition.code == UserAchievement.code)
                .where(UserAchievement.user_id == user_id)
                .order_by(UserAchievement.unlocked_at)
            )
            unlocked = [{"code": b.code, "title": b.title, "unlockedAt": b.unlocked_at.isoformat()} for b in badges]
            out.write(f', "achievements": {json.dumps(unlocked)}}}')
    os.replace(partial, final)  # atomic: the file appears complete or not at all
    return final.stat().st_size


# ================================================================ account deletion

# Children before parents (foreign keys), the user row last (app/models/).
DELETE_ORDER = [
    "habit_entries",
    "routine_checks",
    "goal_progress",
    "routine_items",
    "goals",
    "routines",
    "habits",
    "user_achievements",
    "notifications",
    "sync_mutations",
    "data_exports",
    "refresh_tokens",
    "user_settings",
    "user_change_counters",
]


async def delete_account(ctx: dict, user_id: str) -> dict:
    the_id = uuid.UUID(user_id)
    async with ctx["sessions"]() as db:
        user = await db.get(User, the_id)
        if user is None:
            return {"deleted": "already"}
        if user.deletion_requested_at is None:
            # Never delete an account nobody asked to delete (a stray or forged job).
            logger.error("delete_account for %s, which did not request deletion: refused", the_id)
            return {"deleted": "refused"}
        files = [export_path(export_id) for export_id in await db.scalars(select(DataExport.id).where(DataExport.user_id == the_id))]

    for path in files:
        path.unlink(missing_ok=True)
    counts: dict[str, int] = {}
    for table in DELETE_ORDER:
        counts[table] = await _delete_in_batches(ctx["sessions"], table, the_id)
    async with ctx["sessions"]() as db:
        await db.execute(text("DELETE FROM users WHERE id = :user_id"), {"user_id": the_id})
        await db.commit()
    logger.info("Account %s deleted: %s", the_id, counts)
    return counts


async def _delete_in_batches(sessions, table: str, user_id: uuid.UUID) -> int:
    # `table` comes from DELETE_ORDER above, never from a request.
    statement = text(
        f"DELETE FROM {table} WHERE ctid IN (SELECT ctid FROM {table} WHERE user_id = :user_id LIMIT :batch)"  # noqa: S608
    )
    total = 0
    while True:
        async with sessions() as db:  # one short transaction per batch
            deleted = (await db.execute(statement, {"user_id": user_id, "batch": BATCH})).rowcount
            await db.commit()
        total += deleted
        if deleted < BATCH:
            return total


# ================================================================ purge

# (table, "may this tombstone go?"). Leaves first, so a parent whose last child
# tombstone is purged in this run can go in the same run.
PURGE_RULES = [
    ("habit_entries", "true"),
    ("routine_checks", "true"),
    ("goal_progress", "true"),
    ("routine_items", "NOT EXISTS (SELECT 1 FROM routine_checks c WHERE c.item_id = t.id)"),
    ("routines", "NOT EXISTS (SELECT 1 FROM routine_items i WHERE i.routine_id = t.id)"),
    ("goals", "NOT EXISTS (SELECT 1 FROM goal_progress p WHERE p.goal_id = t.id)"),
    (
        "habits",
        "NOT EXISTS (SELECT 1 FROM habit_entries e WHERE e.habit_id = t.id)"
        " AND NOT EXISTS (SELECT 1 FROM routine_items i WHERE i.linked_habit_id = t.id)"
        " AND NOT EXISTS (SELECT 1 FROM goals g WHERE g.habit_id = t.id)",
    ),
]

# Delete a batch of old tombstones AND raise each affected user's purged_version
# to the highest version deleted, in ONE statement (data-modifying CTEs).
PURGE_SQL = """
WITH gone AS (
    DELETE FROM {table}
    WHERE ctid IN (
        SELECT ctid FROM {table} t
        WHERE t.deleted_at < :cutoff AND {rule}
        LIMIT :batch
    )
    RETURNING user_id, version
),
horizon AS (
    UPDATE user_change_counters c
    SET purged_version = greatest(c.purged_version, g.max_version)
    FROM (SELECT user_id, max(version) AS max_version FROM gone GROUP BY user_id) AS g
    WHERE c.user_id = g.user_id
    RETURNING 1
)
SELECT count(*) FROM gone
"""


async def purge(ctx: dict) -> dict:
    """Cron, nightly (03:17 UTC: a quiet hour, and not on the hour like everyone else's jobs)."""
    now = clock.utc_now()
    counts: dict[str, int] = {}
    tombstone_cutoff = now - timedelta(days=settings.tombstone_retention_days)
    for table, rule in PURGE_RULES:
        statement = text(PURGE_SQL.format(table=table, rule=rule))  # fixed strings only
        total = 0
        while True:
            async with ctx["sessions"]() as db:
                deleted = await db.scalar(statement, {"cutoff": tombstone_cutoff, "batch": BATCH})
                await db.commit()
            total += deleted
            if deleted < BATCH:
                break
        counts[table] = total

    async with ctx["sessions"]() as db:
        counts["sync_mutations"] = (
            await db.execute(
                text("DELETE FROM sync_mutations WHERE created_at < :cutoff"),
                {"cutoff": now - timedelta(days=settings.sync_mutation_retention_days)},
            )
        ).rowcount
        counts["notifications"] = (
            await db.execute(
                text("DELETE FROM notifications WHERE status <> 'PENDING' AND created_at < :cutoff"),
                {"cutoff": now - timedelta(days=settings.notification_retention_days)},
            )
        ).rowcount
        expired = list(await db.scalars(select(DataExport).where(DataExport.expires_at < now)))
        for export in expired:
            export_path(export.id).unlink(missing_ok=True)
            await db.delete(export)
        counts["data_exports"] = len(expired)
        await db.commit()
    logger.info("Purge: %s", counts)
    return counts


# ================================================================ lost jobs


async def requeue_stale_requests(ctx: dict) -> None:
    """
    The backstop for app/core/queue.py's best-effort enqueue: exports still
    PENDING a minute later, exports RUNNING far too long (the worker died
    mid-way), and accounts marked for deletion a minute ago but still here.
    """
    now = clock.utc_now()
    async with ctx["sessions"]() as db:
        await db.execute(
            text("UPDATE data_exports SET status = 'PENDING' WHERE status = 'RUNNING' AND updated_at < :cutoff"),
            {"cutoff": now - RUNNING_TOO_LONG},
        )
        exports = list(
            await db.scalars(
                select(DataExport.id).where(DataExport.status == ExportStatus.PENDING, DataExport.created_at < now - STALE_AFTER)
            )
        )
        deletions = list(
            await db.scalars(select(User.id).where(User.deletion_requested_at < now - STALE_AFTER))
        )
        await db.commit()
    for export_id in exports:
        await ctx["redis"].enqueue_job("build_export", str(export_id), _job_id=f"export:{export_id}")
    for user_id in deletions:
        await ctx["redis"].enqueue_job("delete_account", str(user_id), _job_id=f"delete-account:{user_id}")
