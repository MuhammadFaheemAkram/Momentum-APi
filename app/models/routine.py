"""
Routines (Phase 3): an ordered checklist, ticked off day by day.

    routines         Morning Routine (MORNING)
    routine_items    "Make the bed" (rank "V"), "Drink water" (rank "l"), ...
    routine_checks   "Make the bed" was done on 2026-12-01

THREE IDEAS FROM EARLIER PHASES, REUSED
  - client ids (habits, Phase 1): routines and items get their UUID on the phone
  - natural keys (entries, Phase 2): a check is (item, local_date), so two
    phones ticking the same item on the same day hit the same row
  - tombstones: uncheck / delete set deleted_at

AND ONE NEW: the item ORDER is a fractional `rank` (app/domain/ranks.py),
not an integer position. Moving an item changes only that item's row.

Android's `isCompleted` on the item never reset (ticked once = ticked
forever). Per-day checks reset by themselves: tomorrow has no rows yet.
"""

import uuid
from datetime import date

from sqlalchemy import CheckConstraint, Date, Enum, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, SyncColumnsMixin, TimestampMixin
from app.models.enums import RoutinePeriod


class Routine(SyncColumnsMixin, TimestampMixin, Base):
    __tablename__ = "routines"
    __table_args__ = (Index("ix_routines_user_id_version", "user_id", "version"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)  # from the client
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(500), default="", server_default="")
    period: Mapped[RoutinePeriod] = mapped_column(Enum(RoutinePeriod, name="routine_period"))


class RoutineItem(SyncColumnsMixin, TimestampMixin, Base):
    __tablename__ = "routine_items"

    __table_args__ = (
        # The same rule as is_valid_rank(): base-62 digits, not ending in "0".
        # `~` is PostgreSQL's regular-expression match.
        CheckConstraint("rank ~ '^[0-9A-Za-z]*[1-9A-Za-z]$'", name="rank_format"),
        Index("ix_routine_items_user_id_version", "user_id", "version"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)  # from the client
    routine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("routines.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(100))

    # COLLATE "C" = compare byte by byte. The database's default collation
    # (en_US.UTF-8 here) sorts like a dictionary: "a" before "Z", ignoring
    # case at first. That scrambles base-62 ranks ("Z" < "a" in ASCII).
    # tests/test_routines.py has a test that fails without this.
    rank: Mapped[str] = mapped_column(String(64, collation="C"))

    # Optional: the habit this step belongs to ("Drink a glass of water" ->
    # the Drink Water habit), so the apps can show its status next to it.
    linked_habit_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("habits.id", ondelete="SET NULL"))


class RoutineCheck(SyncColumnsMixin, TimestampMixin, Base):
    """One ticked item on one LOCAL day. Unticking = tombstone."""

    __tablename__ = "routine_checks"
    __table_args__ = (Index("ix_routine_checks_user_id_version", "user_id", "version"),)

    item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("routine_items.id", ondelete="CASCADE"), primary_key=True)
    local_date: Mapped[date] = mapped_column(Date, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
