"""
The `habit_entries` table (Phase 2): what happened on ONE habit on ONE local day.

    habit_id     local_date    status    count   note
    7c9e...      2026-12-01    DONE      8       "with lemon"
    7c9e...      2026-12-02    SKIPPED   0       "flight"

A NATURAL PRIMARY KEY: (habit_id, local_date)
---------------------------------------------
Habits got a random UUID from the phone. Entries don't need one, and
shouldn't have one: "Drink water on 1 December" can only exist ONCE.

Picture both phones offline on 1 December, both ticking "Drink water". With
a UUID per entry, each phone invents its own id, and after syncing there are
TWO entries for one day (a double count, or a unique-constraint fight).
With the key (habit, date), both phones are talking about the SAME row, so
the server can merge them (Phase 5: "done beats a stale skip"). The rule:
when the real-world thing has a natural identity, make it the key.

Android analogy: Room's `primaryKeys = ["habitId", "localDate"]` instead of
the current `id = "${habitId}_${epochDay}"` string (the same idea, but with
the epochDay bug inside it).

`user_id` is stored even though the habit already knows its user: Phase 4's
"everything of MINE that changed since 57" must not need a join.

The date is a DATE (see app/core/local_time.py), and the entry is a synced
row: version + tombstone (undo = deleted_at, and a later check-in on the
same day brings the same row back).
"""

import uuid
from datetime import date

from sqlalchemy import CheckConstraint, Date, Enum, ForeignKey, Index, SmallInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, SyncColumnsMixin, TimestampMixin
from app.models.enums import EntryStatus


class HabitEntry(SyncColumnsMixin, TimestampMixin, Base):
    __tablename__ = "habit_entries"

    __table_args__ = (
        # DONE needs at least 1; SKIPPED is always 0. (No NULL trap here:
        # status and count are both NOT NULL.)
        CheckConstraint(
            "(status = 'DONE' AND count BETWEEN 1 AND 1000) OR (status = 'SKIPPED' AND count = 0)",
            name="count_matches_status",
        ),
        # Phase 4: "my rows changed since version N" (GET /sync/changes). The
        # same index also serves every "my rows" query (user_id is its first
        # column), so the old single-column user_id index was dropped.
        Index("ix_habit_entries_user_id_version", "user_id", "version"),
    )

    habit_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("habits.id", ondelete="CASCADE"), primary_key=True)
    local_date: Mapped[date] = mapped_column(Date, primary_key=True)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    status: Mapped[EntryStatus] = mapped_column(Enum(EntryStatus, name="entry_status"))
    count: Mapped[int] = mapped_column(SmallInteger)
    note: Mapped[str] = mapped_column(String(500), default="", server_default="")

    def __repr__(self) -> str:
        return f"<HabitEntry {self.local_date} {self.status} x{self.count}>"
