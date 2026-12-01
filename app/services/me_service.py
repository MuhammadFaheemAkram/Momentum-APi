"""
MeService (Phase 7): the notification inbox and the data lifecycle.

    notifications       GET  /notifications               SENT pushes, newest first
    request_export      POST /me/exports                  202 + a job (one at a time)
    get_export          GET  /me/exports/{id}             its status
    export_file         GET  /me/exports/{id}/file        the JSON, streamed
    request_deletion    POST /me/delete-account           202; the account is closed AT ONCE,
                                                          its data deleted by a job
    reset_progress      POST /me/reset-progress           check-ins, ticks, goal counts and
                                                          badges gone; habits, routines and goals stay

RESET PROGRESS IS A SYNCED CHANGE
---------------------------------
The other devices must learn that every check-in is gone, so check-ins are
TOMBSTONED (not deleted), each with a new version, like any delete. That's
thousands of rows in ONE UPDATE, which skips the ORM's flush hook
(app/core/versions.py), so it reserves the versions itself:
allocate_versions(n) -> base, and row_number() numbers the rows base+1...
"""

import uuid
from pathlib import Path

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.exports import export_path
from app.core.queue import enqueue
from app.core.security import verify_password
from app.core.versions import allocate_versions, lock_counter
from app.models import (
    DataExport,
    ExportStatus,
    Notification,
    NotificationStatus,
    RefreshToken,
    User,
    UserAchievement,
)
from app.schemas.me import (
    AccountDeletionResponse,
    DataExportResponse,
    NotificationResponse,
    ResetProgressResponse,
)


class WrongPasswordError(ForbiddenError):
    code = "WRONG_PASSWORD"


# (table, its key columns): tombstoned by reset_progress, with fresh versions.
RESETTABLE = [("habit_entries", "habit_id, local_date"), ("routine_checks", "item_id, local_date"), ("goal_progress", "goal_id, period_start")]

COUNT_LIVE_SQL = "SELECT count(*) FROM {table} WHERE user_id = :user_id AND deleted_at IS NULL"
TOMBSTONE_ALL_SQL = """
UPDATE {table} AS t
SET deleted_at = :now, updated_at = :now, version = :base + r.n
FROM (
    SELECT {keys}, row_number() OVER (ORDER BY {keys}) AS n
    FROM {table}
    WHERE user_id = :user_id AND deleted_at IS NULL
) AS r
WHERE ({key_match})
"""


class MeService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    # ------------------------------------------------------------ inbox

    async def notifications(self, limit: int) -> list[NotificationResponse]:
        rows = await self.db.scalars(
            select(Notification)
            .where(Notification.user_id == self.user.id, Notification.status == NotificationStatus.SENT)
            .order_by(Notification.sent_at.desc(), Notification.id)
            .limit(limit)
        )
        return [NotificationResponse.model_validate(row) for row in rows]

    # ------------------------------------------------------------ export

    async def request_export(self) -> DataExportResponse:
        """One export at a time: asking again while one is under way returns that one."""
        running = await self.db.scalar(
            select(DataExport).where(
                DataExport.user_id == self.user.id,
                DataExport.status.in_([ExportStatus.PENDING, ExportStatus.RUNNING]),
            )
        )
        if running is not None:
            return _export_response(running)
        export = DataExport(user_id=self.user.id, status=ExportStatus.PENDING, created_at=clock.utc_now())
        self.db.add(export)
        await self.db.commit()  # the row FIRST: it's the durable request (app/core/queue.py)
        await enqueue("build_export", str(export.id), job_id=f"export:{export.id}")
        return _export_response(export)

    async def get_export(self, export_id: uuid.UUID) -> DataExportResponse:
        return _export_response(await self._my_export(export_id))

    async def export_file(self, export_id: uuid.UUID) -> Path:
        export = await self._my_export(export_id)
        path = export_path(export.id)
        if export.status != ExportStatus.READY or not path.exists():
            raise NotFoundError("This export has no file (not ready yet, or expired).")
        return path

    async def _my_export(self, export_id: uuid.UUID) -> DataExport:
        export = await self.db.get(DataExport, export_id)
        if export is None or export.user_id != self.user.id:
            raise NotFoundError("Export not found.")
        return export

    # ------------------------------------------------------------ account deletion

    async def request_deletion(self, password: str) -> AccountDeletionResponse:
        await self._check_password(password)
        now = clock.utc_now()
        self.user.is_active = False  # no more logins or requests, from this moment
        self.user.deletion_requested_at = now
        await self.db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == self.user.id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await self.db.commit()
        await enqueue("delete_account", str(self.user.id), job_id=f"delete-account:{self.user.id}")
        return AccountDeletionResponse(
            status="SCHEDULED",
            detail="Your account is closed. All its data will be deleted within a few minutes.",
        )

    # ------------------------------------------------------------ reset

    async def reset_progress(self, password: str) -> ResetProgressResponse:
        await self._check_password(password)
        await lock_counter(self.db, self.user.id)  # no other write of mine until this commits
        now = clock.utc_now()
        counts = {}
        for table, keys in RESETTABLE:
            live = await self.db.scalar(text(COUNT_LIVE_SQL.format(table=table)), {"user_id": self.user.id})
            if live:
                base = await allocate_versions(self.db, self.user.id, live)
                key_match = " AND ".join(f"t.{key.strip()} = r.{key.strip()}" for key in keys.split(","))
                statement = text(TOMBSTONE_ALL_SQL.format(table=table, keys=keys, key_match=key_match))
                await self.db.execute(statement, {"user_id": self.user.id, "now": now, "base": base})
            counts[table] = live
        badges = await self.db.scalar(select(func.count()).select_from(UserAchievement).where(UserAchievement.user_id == self.user.id))
        await self.db.execute(text("DELETE FROM user_achievements WHERE user_id = :user_id"), {"user_id": self.user.id})
        await self.db.commit()
        return ResetProgressResponse(
            habit_entries=counts["habit_entries"],
            routine_checks=counts["routine_checks"],
            goal_progress=counts["goal_progress"],
            achievements=badges,
        )

    async def _check_password(self, password: str) -> None:
        if not await verify_password(password, self.user.hashed_password):
            raise WrongPasswordError("The password is wrong.")


def _export_response(export: DataExport) -> DataExportResponse:
    ready = export.status == ExportStatus.READY
    return DataExportResponse(
        id=export.id,
        status=export.status,
        created_at=export.created_at,
        finished_at=export.finished_at,
        expires_at=export.expires_at,
        size_bytes=export.size_bytes,
        download_path=f"/api/v1/me/exports/{export.id}/file" if ready else None,
    )
