"""
HabitRepository: queries for the `habits` table.

The interesting one is insert_if_absent(): the safe way to "create with a
client id" when the same request can arrive twice at the same moment.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.versions import next_version
from app.models import Habit


class HabitRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_for_update(self, habit_id: uuid.UUID) -> Habit | None:
        """
        The habit with this id, WHOEVER owns it, locked (FOR UPDATE) until commit.

        Not filtered by user on purpose: the service must tell "nobody has
        this id" (create it) from "someone else has it" (409 ID_TAKEN).

        The lock makes writes to ONE habit take turns: two PUTs or PATCHes
        on the same habit can't both read version 3 and both write version 4.
        populate_existing=True: overwrite any copy the session already holds
        with the freshly locked values (the identity-map gotcha, SpendWise Phase 4).
        """
        statement = (
            select(Habit).where(Habit.id == habit_id).with_for_update().execution_options(populate_existing=True)
        )
        return (await self.db.scalars(statement)).first()

    async def insert_if_absent(self, values: dict) -> Habit | None:
        """
        INSERT ... ON CONFLICT (id) DO NOTHING RETURNING *

        Returns the new Habit, or None if a row with this id appeared first.

        THE RACE IT HANDLES
        A phone on a bad network sends PUT /habits/42, times out, and sends it
        again. Both requests can arrive at the same moment:

            request A: SELECT ... 42   -> nothing         request B: SELECT ... 42 -> nothing
            request A: INSERT 42       -> ok              request B: INSERT 42     -> ?

        A plain INSERT in B would fail with a unique violation -> 409, and the
        phone would think its habit was rejected. With ON CONFLICT DO NOTHING,
        B's INSERT WAITS until A commits, then inserts nothing and returns no
        row. The service then reads (and locks) A's row and treats B as a
        normal replace: the same body, so nothing changes. One 201, one 200,
        version 1. tests/test_habits.py fires both at once to prove it.

        Android analogy: Room's @Insert(onConflict = IGNORE), except the
        database tells us whether it inserted.
        """
        # Phase 4: a Core INSERT skips the flush hook, so it takes its version itself.
        values = {**values, "version": await next_version(self.db, values["user_id"])}
        statement = insert(Habit).values(**values).on_conflict_do_nothing(index_elements=["id"]).returning(Habit)
        # execution_options: load the returned row as a proper ORM object in this session.
        result = await self.db.scalars(statement, execution_options={"populate_existing": True})
        return result.first()

    async def list_for_user(self, user_id: uuid.UUID, archived: bool) -> list[Habit]:
        """Live (not deleted) habits, oldest first. `archived` picks active or archived ones."""
        statement = select(Habit).where(Habit.user_id == user_id, Habit.deleted_at.is_(None))
        if archived:
            statement = statement.where(Habit.archived_at.is_not(None))
        else:
            statement = statement.where(Habit.archived_at.is_(None))
        statement = statement.order_by(Habit.created_at, Habit.id)
        return list(await self.db.scalars(statement))
