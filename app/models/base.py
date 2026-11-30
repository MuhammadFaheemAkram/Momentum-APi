"""
Shared building blocks for every database model.

Base, the naming convention, UUIDPrimaryKeyMixin and TimestampMixin are
carried over from Evently unchanged. SyncColumnsMixin is NEW in Momentum.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, MetaData, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Predictable constraint names (ck_habits_schedule_shape, fk_..., uq_...) make
# later migrations ("drop constraint X") easy. Without this, PostgreSQL invents names.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Parent of all models. Alembic reads Base.metadata to generate migrations."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class UUIDPrimaryKeyMixin:
    """
    `id` holding a random UUID that the SERVER generates (users, refresh tokens).

    Rows the PHONE creates (habits, and later entries, goals, routines) don't
    use this mixin: their id has NO default, because the client must send it.
    See app/models/habit.py for why.
    """

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    """
    created_at / updated_at, filled by PostgreSQL itself (TIMESTAMPTZ, UTC).

    eager_defaults=True: PostgreSQL computes updated_at during the UPDATE, and
    SQLAlchemy fetches it IN THE SAME STATEMENT (UPDATE ... RETURNING
    updated_at). Without it, reading `habit.updated_at` after a commit would
    need a hidden SELECT, which async code can't run (MissingGreenlet, the
    bug Evently's Phase 3 tests found).
    """

    __mapper_args__ = {"eager_defaults": True}

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class SyncColumnsMixin:
    """
    NEW IN MOMENTUM: the two columns every SYNCED row carries.

        version     BIGINT     goes up every time the row changes
        deleted_at  TIMESTAMPTZ NULL = alive; set = deleted (a TOMBSTONE)

    WHY A VERSION?
    Two phones edit the same habit offline. When they sync, the server must
    know which copy each phone started from. "I edited version 3" lets the
    server spot that someone else already made version 4 (Phase 4: If-Match
    -> 412; Phase 5: merge field by field). In Phase 1 it's simply 1, 2, 3...
    per row; Phase 4 takes the number from a per-user counter instead, so
    "everything that changed since 57" becomes one indexed query.

    WHY A TOMBSTONE INSTEAD OF DELETE?
    A phone that was offline asks "what changed since I last synced?". A row
    that was really DELETEd is simply absent: the phone can't tell "deleted"
    from "unchanged", and keeps showing it forever. A tombstone is a change
    like any other, so it reaches every device. (Phase 7 purges old ones.)

    Android analogy: what Room would need for a two-way sync, the same columns
    you'd add to an @Entity: `version: Long`, `deletedAt: Instant?`.
    """

    version: Mapped[int] = mapped_column(BigInteger, default=1, server_default="1")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None
