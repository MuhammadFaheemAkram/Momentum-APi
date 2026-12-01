"""
The `users` table: everyone who logs in. (Momentum has no roles: every user
owns only their own data, as in SpendWise.)

Settings live in their own table (app/models/user_settings.py), because
they SYNC between devices with their own version, like a habit does.
"""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.user_settings import UserSettings


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "users"

    # Stored lower-case (the schema normalizes it), so UNIQUE is enough to stop
    # "Ali@x.com" and "ali@x.com" from both registering. 320 = max email length.
    email: Mapped[str] = mapped_column(String(320), unique=True)
    full_name: Mapped[str] = mapped_column(String(100))

    # NEVER the password itself, only its Argon2 hash (app/core/security.py).
    hashed_password: Mapped[str] = mapped_column(String(255))

    # A disabled account can't use the API (403), but its data is kept.
    is_active: Mapped[bool] = mapped_column(default=True, server_default="true")
    # Phase 7: DELETE /me sets this and is_active=false at once (no more logins);
    # a background job then deletes the data in batches (app/jobs/lifecycle.py).
    deletion_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # One-to-one. lazy="raise": async code must load it on purpose
    # (selectinload / a separate query), never by accident.
    settings: Mapped["UserSettings"] = relationship(back_populates="user", lazy="raise")

    def __repr__(self) -> str:
        return f"<User {self.email!r}>"
