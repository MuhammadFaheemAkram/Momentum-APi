"""EntryRepository: queries for `habit_entries` (Phase 2)."""

import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import HabitEntry


class EntryRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get(self, habit_id: uuid.UUID, local_date: date) -> HabitEntry | None:
        """
        One entry by its natural key (tombstones included). A composite
        primary key is passed to db.get() as a tuple, in column order.

        No row lock here: the service already holds the HABIT's lock
        (FOR UPDATE), and every write to this habit's entries takes that
        lock first, so they can't race (see EntryService).
        """
        return await self.db.get(HabitEntry, (habit_id, local_date), populate_existing=True)

    async def add(self, entry: HabitEntry) -> HabitEntry:
        self.db.add(entry)
        await self.db.flush()
        return entry

    async def list_between(self, habit_id: uuid.UUID, start: date, end: date) -> list[HabitEntry]:
        """Live entries from `start` to `end` (both included), oldest first."""
        statement = (
            select(HabitEntry)
            .where(
                HabitEntry.habit_id == habit_id,
                HabitEntry.deleted_at.is_(None),
                HabitEntry.local_date.between(start, end),
            )
            .order_by(HabitEntry.local_date)
        )
        return list(await self.db.scalars(statement))
