"""
SyncedRepository: the Phase 1 "client id" pattern, written ONCE for every
synced table (routines, routine items, goals; later phases reuse it).

    get_for_update(id)       the row with this id (any owner, tombstones too), locked
    insert_if_absent(values) INSERT ... ON CONFLICT DO NOTHING RETURNING *
    apply(row, values)       copy what differs; version + 1 only if something did

HabitRepository (Phase 1) is the same idea written out for one table; it
stays as it is, with its long explanations. This is the generic version.

Generic[ModelT]: Python's version of a Kotlin generic class,
`class SyncedRepository<T : SyncedEntity>(private val model: KClass<T>)`.
"""

import uuid
from typing import Generic, TypeVar

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import Base

ModelT = TypeVar("ModelT", bound=Base)


class SyncedRepository(Generic[ModelT]):
    def __init__(self, db: AsyncSession, model: type[ModelT]):
        self.db = db
        self.model = model

    async def get_for_update(self, row_id: uuid.UUID) -> ModelT | None:
        statement = (
            select(self.model)
            .where(self.model.id == row_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.db.scalars(statement)).first()

    async def insert_if_absent(self, values: dict) -> ModelT | None:
        """None = a row with this id appeared first (a retry racing itself)."""
        statement = insert(self.model).values(**values).on_conflict_do_nothing(index_elements=["id"]).returning(self.model)
        result = await self.db.scalars(statement, execution_options={"populate_existing": True})
        return result.first()


def apply(row, values: dict) -> bool:
    """Copy the values that differ onto `row`; bump its version if any did. Returns "changed?"."""
    changed = False
    for column, value in values.items():
        if getattr(row, column) != value:
            setattr(row, column, value)
            changed = True
    if changed:
        row.version = row.version + 1
    return changed


def revive_or_apply(row, values: dict) -> bool:
    """
    For rows keyed by a natural key (checks, progress): a tombstone comes back
    to life with the new values; a live row changes only what differs.
    Returns True if the row was a tombstone (= "created" from the user's view).
    """
    if row.deleted_at is not None:
        row.deleted_at = None
        for column, value in values.items():
            setattr(row, column, value)
        row.version = row.version + 1
        return True
    apply(row, values)
    return False
