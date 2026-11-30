"""
EntryService: check-ins (Phase 2).

    put     PUT    /habits/{id}/entries/{date}    done / skipped / count / note
    delete  DELETE /habits/{id}/entries/{date}    undo (a tombstone)
    list    GET    /habits/{id}/entries?from=&to=
    today   GET    /today                         what's due on the user's local date

WHICH DATES MAY BE CHECKED IN?
------------------------------
  - not before the habit's start date
  - not after the LATEST DATE ANYWHERE ON EARTH

Why not "not after the user's today"? The phone and the server can disagree
about today. Sara (settings: Karachi) lands in Tokyo at 01:00 on 2 December
and ticks her habit before the app has sent the new zone. Her phone says
2 December; the server, still thinking Karachi, says 1 December. Rejecting
her check-in would lose real data, and offline it would fail again on every
sync. So the server only refuses dates that are in the future EVERYWHERE:
past "today" in UTC+14 (Kiribati, the first place to start each new day).

An entry dated "tomorrow" for the user's current zone is simply not counted
yet: the streak rules only look at days up to the user's today
(app/domain/streaks.py), and it starts counting when that day arrives.

ONE LOCK FOR A HABIT AND ITS ENTRIES
------------------------------------
Every write here first locks the HABIT row (FOR UPDATE). Two check-ins for
the same habit (two phones, or a retry) therefore take turns, so the entry
upsert needs no ON CONFLICT trick, and a check-in can't slip in while the
habit is being deleted. The cost: one habit's check-ins are serialized,
which is fine (a person doesn't tick one habit 100 times a second).
Phase 3's achievements read this habit's history inside the same lock.
"""

import uuid
from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.exceptions import BusinessRuleError, GoneError, NotFoundError
from app.core.local_time import local_today
from app.models import EntryStatus, Habit, HabitEntry, User
from app.repositories import HabitRepository
from app.repositories.entry_repository import EntryRepository
from app.schemas.entry import CheckInResponse, EntryPut, EntryResponse, TodayResponse
from app.services.achievement_service import AchievementService
from app.services.habit_service import DELETED_MESSAGE, NOT_FOUND_MESSAGE, HabitService

# The first time zone to reach each new day (UTC+14, no daylight saving).
EARLIEST_ZONE = "Pacific/Kiritimati"
MAX_RANGE_DAYS = 366
DEFAULT_RANGE_DAYS = 30


class EntryService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user
        self.habits = HabitRepository(db)
        self.entries = EntryRepository(db)
        self.habit_service = HabitService(db, user)

    # ---------------------------------------------------------------- writes

    async def put(self, habit_id: uuid.UUID, local_date: date, data: EntryPut) -> tuple[CheckInResponse, bool]:
        """Record the day. Returns (entry + habit with fresh stats, True if the day had no live entry)."""
        habit = self._owned_and_alive(await self.habits.get_for_update(habit_id))
        self._check_date(habit, local_date)

        if data.status == EntryStatus.DONE:
            count = data.count if data.count is not None else habit.target_per_day
        else:
            count = 0
        values = {"status": data.status, "count": count, "note": data.note}

        entry = await self.entries.get(habit_id, local_date)
        created = entry is None or entry.is_deleted
        if entry is None:
            entry = await self.entries.add(
                HabitEntry(habit_id=habit_id, local_date=local_date, user_id=self.user.id, version=1, **values)
            )
        elif entry.is_deleted:
            # The same day again after an undo: the SAME row comes back (the
            # key is the day), with a new version so other devices see it.
            entry.deleted_at = None
            for field, value in values.items():
                setattr(entry, field, value)
            entry.version = entry.version + 1
        else:
            changed = False
            for field, value in values.items():
                if getattr(entry, field) != value:
                    setattr(entry, field, value)
                    changed = True
            if changed:
                entry.version = entry.version + 1

        # Phase 3: the rules engine, in THIS transaction (app/services/achievement_service.py).
        await self.db.flush()  # send the entry first, so the engine's queries see it
        new_achievements = await AchievementService(self.db, self.user).evaluate(await self.habit_service.calendar())

        await self.db.commit()
        habit_response = (await self.habit_service.respond([habit]))[0]
        return (
            CheckInResponse(entry=EntryResponse.of(entry), habit=habit_response, new_achievements=new_achievements),
            created,
        )

    async def delete(self, habit_id: uuid.UUID, local_date: date) -> None:
        """Undo a day. Repeat-safe: a second DELETE is a no-op (204)."""
        self._owned_and_alive(await self.habits.get_for_update(habit_id))
        entry = await self.entries.get(habit_id, local_date)
        if entry is None:
            raise NotFoundError("Nothing was recorded for this habit on that day.")
        if not entry.is_deleted:
            entry.deleted_at = clock.utc_now()
            entry.version = entry.version + 1
        await self.db.commit()

    # ----------------------------------------------------------------- reads

    async def list(self, habit_id: uuid.UUID, start: date | None, end: date | None) -> list[EntryResponse]:
        habit = self._owned_and_alive(await self.db.get(Habit, habit_id))
        if end is None:
            end = (await self.habit_service.calendar()).today
        if start is None:
            start = end - timedelta(days=DEFAULT_RANGE_DAYS - 1)
        if start > end:
            raise BusinessRuleError("`from` must not be after `to`.")
        if (end - start).days + 1 > MAX_RANGE_DAYS:
            raise BusinessRuleError(f"Ask for at most {MAX_RANGE_DAYS} days at a time.")
        entries = await self.entries.list_between(habit.id, start, end)
        return [EntryResponse.of(entry) for entry in entries]

    async def today(self) -> TodayResponse:
        """Active habits that are due on the user's local date, with their progress."""
        calendar = await self.habit_service.calendar()
        habits = await self.habits.list_for_user(self.user.id, archived=False)
        responses = await self.habit_service.respond(habits)
        due = [response for response in responses if response.stats.due_today]
        return TodayResponse(date=calendar.today, time_zone=calendar.time_zone, habits=due)

    # --------------------------------------------------------------- helpers

    def _owned_and_alive(self, habit: Habit | None) -> Habit:
        if habit is None or habit.user_id != self.user.id:
            raise NotFoundError(NOT_FOUND_MESSAGE)
        if habit.is_deleted:
            raise GoneError(DELETED_MESSAGE)
        return habit

    @staticmethod
    def _check_date(habit: Habit, local_date: date) -> None:
        if local_date < habit.start_date:
            raise BusinessRuleError(f"This habit starts on {habit.start_date.isoformat()}.")
        latest = local_today(EARLIEST_ZONE)
        if local_date > latest:
            raise BusinessRuleError(f"{local_date.isoformat()} hasn't started anywhere yet. Check in on the day itself.")
