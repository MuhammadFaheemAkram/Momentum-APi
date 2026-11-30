"""
The `habits` table: a habit the user tracks.

THE ID COMES FROM THE PHONE (new in Momentum)
---------------------------------------------
In SpendWise and Evently the SERVER chose every id: POST /accounts, and the
answer says "your account is 3f2b...". That can't work offline. The user
creates "Drink water" in a tunnel, ticks it off, renames it, and the phone
must store all of that against SOME id before the server has ever heard of
the habit. So the phone generates a random UUID (v4) and the server accepts
it: `PUT /habits/{id}` = "make the habit with THIS id look like this".

Two phones can't pick the same id by accident (122 random bits). A client
that sends someone ELSE's id gets 409 ID_TAKEN (app/core/exceptions.py).

Android analogy: `UUID.randomUUID().toString()` in the ViewModel instead of
Room's `autoGenerate = true`. (The app's current ids, "habit_<uuid>", become
plain UUIDs in its integration phase.)

THE SCHEDULE: three columns, one meaning
----------------------------------------
    schedule_kind   DAILY             WEEKDAYS            WEEKLY_TARGET
    weekdays        NULL              {1,3,5} (Mon/Wed/Fri) NULL
    weekly_target   NULL              NULL                 3 ("3x a week")

The API shows it as ONE nested object (a sealed type, see app/schemas/habit.py).
A CHECK constraint makes the database refuse any other combination, so even
a buggy script can't store "WEEKDAYS with no days".

WHAT IS NOT HERE: streaks and completion rates. Both apps store them on the
habit and they go stale the next morning. They're DERIVED from check-ins
(Phase 2), never stored on this row.
"""

import uuid
from datetime import date, datetime, time

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Time,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, SyncColumnsMixin, TimestampMixin
from app.models.enums import HabitCategory, ScheduleKind


class Habit(SyncColumnsMixin, TimestampMixin, Base):
    __tablename__ = "habits"

    __table_args__ = (
        # Exactly one valid shape per kind. `<@` = "is contained in": every
        # weekday is one of 1..7. cardinality() = the number of elements.
        #
        # THE NULL TRAP (found by tests/test_habits.py): a CHECK only REJECTS
        # a row when it's FALSE. NULL counts as passed. cardinality(NULL) is
        # NULL, so without "weekdays IS NOT NULL" the WEEKDAYS branch was
        # NULL instead of FALSE for "WEEKDAYS with no days", the whole OR was
        # NULL, and PostgreSQL stored the broken row.
        CheckConstraint(
            "(schedule_kind = 'DAILY' AND weekdays IS NULL AND weekly_target IS NULL)"
            " OR (schedule_kind = 'WEEKDAYS' AND weekly_target IS NULL"
            "     AND weekdays IS NOT NULL"
            "     AND cardinality(weekdays) BETWEEN 1 AND 7"
            "     AND weekdays <@ ARRAY[1, 2, 3, 4, 5, 6, 7]::smallint[])"
            " OR (schedule_kind = 'WEEKLY_TARGET' AND weekdays IS NULL AND weekly_target BETWEEN 1 AND 7)",
            name="schedule_shape",
        ),
        CheckConstraint("target_per_day BETWEEN 1 AND 100", name="target_per_day_range"),
        CheckConstraint("NOT reminder_enabled OR reminder_time IS NOT NULL", name="reminder_needs_time"),
        # Phase 4: "my rows changed since version N" (GET /sync/changes). The
        # same index also serves every "my rows" query (user_id is its first
        # column), so the old single-column user_id index was dropped.
        Index("ix_habits_user_id_version", "user_id", "version"),
    )

    # No default: the CLIENT sends the id (see above).
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(500), default="", server_default="")
    category: Mapped[HabitCategory] = mapped_column(Enum(HabitCategory, name="habit_category"))

    schedule_kind: Mapped[ScheduleKind] = mapped_column(Enum(ScheduleKind, name="schedule_kind"))
    # A PostgreSQL ARRAY: one column holding {1,3,5}. Fine here because we
    # never join on a weekday; the whole set is read and written together.
    weekdays: Mapped[list[int] | None] = mapped_column(ARRAY(SmallInteger))
    weekly_target: Mapped[int | None] = mapped_column(SmallInteger)

    # How many times a day counts as "done" (Android's goalCount): 8 glasses of water.
    target_per_day: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")

    # Presentation hints for the apps. Android draws Material icons, iOS SF
    # Symbols, so the API stores a short key and each app maps it.
    color: Mapped[str | None] = mapped_column(String(7))  # "#4CAF50"
    icon: Mapped[str | None] = mapped_column(String(64))

    # A LOCAL wall-clock time ("07:30 wherever I am"), not an instant. The
    # PHONE schedules the notification (it works offline); the server only
    # stores it so every device shows the same time.
    reminder_enabled: Mapped[bool] = mapped_column(default=False, server_default="false")
    reminder_time: Mapped[time | None] = mapped_column(Time)

    # The first LOCAL date the habit counts from. A DATE, not a timestamp:
    # see app/core/local_time.py.
    start_date: Mapped[date] = mapped_column(Date)

    # Archived = hidden from Today but kept with its history. Not a delete.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def is_archived(self) -> bool:
        return self.archived_at is not None

    def __repr__(self) -> str:
        return f"<Habit {self.title!r} v{self.version}>"
