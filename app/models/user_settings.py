"""
The `user_settings` table: ONE row per user, created at registration.

    time_zone      "Asia/Karachi": which calendar the user lives in. Every
                   "today" the server computes uses it (app/core/local_time.py)
    week_start     1 = Monday ... 7 = Sunday (ISO). Where a week begins for
                   WEEKLY_TARGET habits and weekly reports
    notifications_enabled, daily_summary_enabled, daily_summary_time
                   used by the jobs in Phase 7 (the 21:00 summary, in the
                   user's own zone)

Theme stays on the phone (DataStore / UserDefaults), as in Evently: it's a
property of the device, not of the account.

WHY ITS OWN TABLE (Evently kept settings on `users`)?
Settings SYNC: change the week start on the iPhone and the Android phone
must learn it. So the row gets the sync columns (a version; never deleted,
so the tombstone stays NULL), and its primary key IS the user id: one row
per user, enforced for free.
"""

import uuid
from datetime import time
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, SmallInteger, String, Time
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, SyncColumnsMixin, TimestampMixin

if TYPE_CHECKING:
    from app.models.user import User


class UserSettings(SyncColumnsMixin, TimestampMixin, Base):
    __tablename__ = "user_settings"

    __table_args__ = (CheckConstraint("week_start BETWEEN 1 AND 7", name="week_start_iso"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)

    # An IANA name, validated by the schema against Python's zone database.
    time_zone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")
    week_start: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")

    notifications_enabled: Mapped[bool] = mapped_column(default=True, server_default="true")
    daily_summary_enabled: Mapped[bool] = mapped_column(default=True, server_default="true")
    # TIME = a wall-clock time with no date and no zone: "21:00 wherever I am".
    daily_summary_time: Mapped[time] = mapped_column(Time, default=time(21, 0), server_default="21:00")

    user: Mapped["User"] = relationship(back_populates="settings", lazy="raise")
