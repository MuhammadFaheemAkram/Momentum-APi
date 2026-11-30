"""
RoutineService (Phase 3): routines, their ordered items, and per-day checks.

    PUT    /routines/{id}                                   create or replace (client id)
    GET    /routines · /routines/{id}                       with items in order + today's checks
    DELETE /routines/{id}                                   tombstone
    PUT    /routines/{id}/items/{itemId}                    create or replace an item
    DELETE /routines/{id}/items/{itemId}                    tombstone
    POST   /routines/{id}/items/{itemId}/move               {"afterItemId": ...} -> a new rank
    PUT    /routines/{id}/items/{itemId}/checks/{date}      tick for that day
    DELETE /routines/{id}/items/{itemId}/checks/{date}      untick

THE PARENT LOCK AGAIN (Phase 2): every write to an item or a check locks the
ROUTINE row first, so all writes to one routine take turns.

MOVE = ONE ROW. The server computes a rank between the new neighbours
(app/domain/ranks.py) and updates only the moved item. A phone offline does
the same computation itself and sends the rank in a PUT.
"""

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import save
from app.core import clock
from app.core.http_cache import IfMatch, check_if_match
from app.core.exceptions import ConflictError, NotFoundError
from app.domain.ranks import rank_between
from app.models import Habit, Routine, RoutineCheck, RoutineItem, User
from app.repositories.synced_repository import SyncedRepository, apply, revive_or_apply
from app.schemas.routine import (
    RoutineItemMove,
    RoutineItemPut,
    RoutineItemResponse,
    RoutinePut,
    RoutineResponse,
    RoutineTodayResponse,
)
from app.services.common import check_id_is_mine, check_linked_habit, check_recordable_day, owned_and_alive
from app.services.settings_service import SettingsService


class RoutineService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user
        self.routines = SyncedRepository(db, Routine)
        self.items = SyncedRepository(db, RoutineItem)

    # ---------------------------------------------------------------- reads

    async def list(self) -> list[RoutineResponse]:
        statement = (
            select(Routine)
            .where(Routine.user_id == self.user.id, Routine.deleted_at.is_(None))
            .order_by(Routine.created_at, Routine.id)
        )
        return await self._respond(list(await self.db.scalars(statement)))

    async def get(self, routine_id: uuid.UUID) -> RoutineResponse:
        routine = owned_and_alive(await self.db.get(Routine, routine_id), self.user, "Routine")
        return (await self._respond([routine]))[0]

    # ------------------------------------------------------------- routines

    async def put(
        self, routine_id: uuid.UUID, data: RoutinePut, if_match: IfMatch | None = None
    ) -> tuple[RoutineResponse, bool]:
        values = {"title": data.title, "description": data.description, "period": data.period}
        routine = await self.routines.get_for_update(routine_id)
        created = False
        if routine is None:
            check_if_match(if_match, None)
            routine = await self.routines.insert_if_absent(
                {"id": routine_id, "user_id": self.user.id, **values}
            )
            created = routine is not None
            if routine is None:  # a retry racing itself: continue as a replace
                routine = await self.routines.get_for_update(routine_id)
        if not created:
            check_id_is_mine(routine, self.user)
            owned_and_alive(routine, self.user, "Routine")
            check_if_match(if_match, routine.version)
            apply(routine, values)
        await save(self.db)
        return (await self._respond([routine]))[0], created

    async def delete(self, routine_id: uuid.UUID, if_match: IfMatch | None = None) -> None:
        routine = await self.routines.get_for_update(routine_id)
        if routine is None or routine.user_id != self.user.id:
            raise NotFoundError("Routine not found.")
        if routine.deleted_at is None:
            check_if_match(if_match, routine.version)
            routine.deleted_at = clock.utc_now()
        await save(self.db)

    # ---------------------------------------------------------------- items

    async def put_item(
        self, routine_id: uuid.UUID, item_id: uuid.UUID, data: RoutineItemPut, if_match: IfMatch | None = None
    ) -> tuple[RoutineResponse, bool]:
        """If-Match here is the ITEM's version (the routine's has its own)."""
        routine = await self._lock_routine(routine_id)
        if data.linked_habit_id is not None:
            check_linked_habit(await self.db.get(Habit, data.linked_habit_id), self.user, "linkedHabitId")

        item = await self.items.get_for_update(item_id)
        values = {"title": data.title, "linked_habit_id": data.linked_habit_id}
        if data.rank is not None:
            values["rank"] = data.rank

        created = False
        if item is None:
            check_if_match(if_match, None)
            rank = data.rank or rank_between(await self._last_rank(routine.id), None)
            item = await self.items.insert_if_absent(
                {
                    "id": item_id,
                    "routine_id": routine.id,
                    "user_id": self.user.id,
                    **values,
                    "rank": rank,
                }
            )
            created = item is not None
            if item is None:
                item = await self.items.get_for_update(item_id)
        if not created:
            check_id_is_mine(item, self.user)
            self._check_item_belongs(item, routine)
            owned_and_alive(item, self.user, "Item")
            check_if_match(if_match, item.version)
            apply(item, values)
        await save(self.db)
        return (await self._respond([routine]))[0], created

    async def delete_item(self, routine_id: uuid.UUID, item_id: uuid.UUID) -> None:
        routine = await self._lock_routine(routine_id)
        item = await self.db.get(RoutineItem, item_id)
        if item is None or item.user_id != self.user.id or item.routine_id != routine.id:
            raise NotFoundError("Item not found.")
        if item.deleted_at is None:
            item.deleted_at = clock.utc_now()
        await save(self.db)

    async def move_item(self, routine_id: uuid.UUID, item_id: uuid.UUID, data: RoutineItemMove) -> RoutineResponse:
        """
        Put the item right after `afterItemId` (or first, for null). Only the
        moved item's row changes: it gets a rank between its new neighbours.
        """
        routine = await self._lock_routine(routine_id)
        item = await self._live_item(routine, item_id)
        # The OTHER live items, in order.
        others = [other for other in await self._live_items(routine.id) if other.id != item.id]

        if data.after_item_id is None:
            before_rank = None
            position = 0
        else:
            index = next((i for i, other in enumerate(others) if other.id == data.after_item_id), None)
            if index is None:
                raise NotFoundError("afterItemId is not an item of this routine.")
            before_rank = others[index].rank
            position = index + 1
        # The next item with a strictly HIGHER rank. Two items can share a
        # rank (two offline phones computed the same one); "between X and X"
        # doesn't exist, so equal ranks are stepped over.
        after_rank = next(
            (other.rank for other in others[position:] if before_rank is None or other.rank > before_rank), None
        )

        apply(item, {"rank": rank_between(before_rank, after_rank)})
        await save(self.db)
        return (await self._respond([routine]))[0]

    # --------------------------------------------------------------- checks

    async def check(self, routine_id: uuid.UUID, item_id: uuid.UUID, day: date) -> tuple[RoutineResponse, bool]:
        """Tick the item for `day`. The key is (item, day): repeat-safe, and two phones meet on one row."""
        check_recordable_day(day)
        routine = await self._lock_routine(routine_id)
        item = await self._live_item(routine, item_id)
        row = await self.db.get(RoutineCheck, (item.id, day), populate_existing=True)
        if row is None:
            self.db.add(RoutineCheck(item_id=item.id, local_date=day, user_id=self.user.id))
            created = True
        else:
            created = revive_or_apply(row, {})
        await save(self.db)
        return (await self._respond([routine]))[0], created

    async def uncheck(self, routine_id: uuid.UUID, item_id: uuid.UUID, day: date) -> None:
        routine = await self._lock_routine(routine_id)
        item = await self._live_item(routine, item_id)
        row = await self.db.get(RoutineCheck, (item.id, day), populate_existing=True)
        if row is not None and row.deleted_at is None:
            row.deleted_at = clock.utc_now()
        # Unticking a day that wasn't ticked is fine: the result is the same.
        await save(self.db)

    # -------------------------------------------------------------- helpers

    async def _lock_routine(self, routine_id: uuid.UUID) -> Routine:
        return owned_and_alive(await self.routines.get_for_update(routine_id), self.user, "Routine")

    async def _live_item(self, routine: Routine, item_id: uuid.UUID) -> RoutineItem:
        item = await self.db.get(RoutineItem, item_id)
        if item is not None and item.routine_id != routine.id:
            item = None  # another routine's item: as good as unknown here
        return owned_and_alive(item, self.user, "Item")

    @staticmethod
    def _check_item_belongs(item: RoutineItem, routine: Routine) -> None:
        if item.routine_id != routine.id:
            raise ConflictError("This item belongs to another routine.")

    async def _live_items(self, routine_id: uuid.UUID) -> list[RoutineItem]:
        statement = (
            select(RoutineItem)
            .where(RoutineItem.routine_id == routine_id, RoutineItem.deleted_at.is_(None))
            # Ties (equal ranks) are broken by id, so every device shows the same order.
            .order_by(RoutineItem.rank, RoutineItem.id)
        )
        return list(await self.db.scalars(statement))

    async def _last_rank(self, routine_id: uuid.UUID) -> str | None:
        items = await self._live_items(routine_id)
        return items[-1].rank if items else None

    async def _respond(self, routines: list[Routine]) -> list[RoutineResponse]:
        if not routines:
            return []
        today = (await SettingsService(self.db, self.user).calendar()).today
        ids = [routine.id for routine in routines]
        item_rows = await self.db.scalars(
            select(RoutineItem)
            .where(RoutineItem.routine_id.in_(ids), RoutineItem.deleted_at.is_(None))
            .order_by(RoutineItem.rank, RoutineItem.id)
        )
        items_by_routine: dict[uuid.UUID, list[RoutineItem]] = {routine_id: [] for routine_id in ids}
        for item in item_rows:
            items_by_routine[item.routine_id].append(item)
        checked = set(
            await self.db.scalars(
                select(RoutineCheck.item_id)
                .join(RoutineItem, RoutineItem.id == RoutineCheck.item_id)
                .where(
                    RoutineItem.routine_id.in_(ids),
                    RoutineCheck.local_date == today,
                    RoutineCheck.deleted_at.is_(None),
                )
            )
        )
        responses = []
        for routine in routines:
            items = [
                RoutineItemResponse(
                    id=item.id,
                    title=item.title,
                    rank=item.rank,
                    linked_habit_id=item.linked_habit_id,
                    version=item.version,
                    checked_today=item.id in checked,
                )
                for item in items_by_routine[routine.id]
            ]
            responses.append(
                RoutineResponse(
                    id=routine.id,
                    title=routine.title,
                    description=routine.description,
                    period=routine.period,
                    version=routine.version,
                    created_at=routine.created_at,
                    updated_at=routine.updated_at,
                    items=items,
                    today=RoutineTodayResponse(
                        date=today, checked=sum(1 for item in items if item.checked_today), total=len(items)
                    ),
                )
            )
        return responses
