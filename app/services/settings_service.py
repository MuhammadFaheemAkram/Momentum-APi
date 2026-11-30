"""
SettingsService: the logged-in user's account settings.

THE VERSION ONLY MOVES ON A REAL CHANGE
Phones will send settings often (the time zone at every app start, like
Evently iOS's TimeZoneSync). If every PATCH bumped the version, each device
would see "settings changed" after every other device's start-up and
download them again for nothing. So the version goes up only when a value
actually differs. The same rule applies to habits.
"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import save
from app.core.http_cache import IfMatch, check_if_match
from app.core.local_time import local_today
from app.models import User, UserSettings
from app.schemas.settings import SettingsResponse, SettingsUpdate


@dataclass(frozen=True)
class UserCalendar:
    """Everything "today" depends on, for one user, at this moment."""

    time_zone: str
    week_start: int
    today: date  # the user's LOCAL date right now


class SettingsService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    async def _load(self, for_update: bool = False) -> UserSettings:
        # db.get() looks up by primary key (here: the user id). with_for_update
        # locks the row, so two PATCHes at once can't both bump 3 -> 4.
        return await self.db.get(
            UserSettings,
            self.user.id,
            with_for_update=for_update,
            populate_existing=for_update,
        )

    async def get(self) -> SettingsResponse:
        return SettingsResponse.model_validate(await self._load())

    async def update(self, data: SettingsUpdate, if_match: IfMatch | None = None) -> SettingsResponse:
        row = await self._load(for_update=True)
        check_if_match(if_match, row.version)
        # Only fields that were SENT (model_fields_set); a null is ignored.
        #
        # NOT data.model_dump(exclude_unset=True): model_dump SERIALIZES, so
        # dailySummaryTime came out as the string "21:30" (our "HH:MM" output
        # format), and asyncpg refused to write a str into a TIME column.
        # getattr() returns the validated Python value: a datetime.time.
        for field in data.model_fields_set:
            value = getattr(data, field)
            if value is None:
                continue
            if getattr(row, field) != value:
                setattr(row, field, value)
        # The version moves only if a value really changed: the before_flush
        # hook checks that (app/core/versions.py).
        await save(self.db)
        return SettingsResponse.model_validate(row)

    async def calendar(self) -> UserCalendar:
        """The user's zone and week start, and what "today" means for them right now."""
        row = await self._load()
        return UserCalendar(time_zone=row.time_zone, week_start=row.week_start, today=local_today(row.time_zone))
