"""
HabitService: a user's habits, with ids chosen by the PHONE.

    list      GET    /habits?archived=      live habits (deleted ones never appear)
    get       GET    /habits/{id}           404 not yours · 410 deleted
    put       PUT    /habits/{id}           create (201) or replace (200)
    patch     PATCH  /habits/{id}           change some fields
    delete    DELETE /habits/{id}           leave a TOMBSTONE; repeat-safe

PUT IS IDEMPOTENT BY DESIGN
---------------------------
"Idempotent" = doing it twice has the same effect as doing it once. Evently
needed an Idempotency-Key table to make POST /rsvp safe to retry, because
each POST created a NEW ticket. PUT with a client id needs nothing extra:
the second PUT finds the habit and replaces it with the same values. The
phone can retry after any timeout without creating a duplicate.

And because the version only goes up on a REAL change, the retry doesn't
even look like an edit to the other devices.

WHAT PHASE 1 DOESN'T PROTECT YET: the "lost update"
---------------------------------------------------
The phone and the tablet both load version 1. The phone renames the habit
("Run"), then the tablet changes its colour with a PUT that still carries
the OLD title. The tablet's PUT silently wins and "Run" is gone. Nothing
in the request says "I'm replacing version 1". tests/test_habits.py shows it
happening. Phase 4 fixes it with If-Match ("only if it's still version 1",
else 412), and Phase 5's sync merges the two edits field by field.
"""

import uuid
from datetime import date, timedelta

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import save
from app.core import clock
from app.core.http_cache import IfMatch, check_if_match
from app.core.exceptions import AppError, BusinessRuleError, GoneError, IdTakenError, NotFoundError
from app.models import Habit, ScheduleKind, User
from app.repositories import HabitRepository
from app.repositories.stats_repository import StatsQuery, StatsRepository
from app.schemas.habit import HabitPatch, HabitPut, HabitResponse, HabitStats, put_values_of
from app.services.settings_service import SettingsService, UserCalendar

NOT_FOUND_MESSAGE = "Habit not found."
DELETED_MESSAGE = "This habit was deleted."

# Start dates: far enough back for imported history, not absurdly far ahead.
EARLIEST_START_DATE = date(2000, 1, 1)
MAX_DAYS_AHEAD = 365


class PatchValidationError(AppError):
    """422 VALIDATION_ERROR for a patch whose RESULT isn't a valid habit."""

    status_code = 422
    code = "VALIDATION_ERROR"


class HabitService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user
        self.habits = HabitRepository(db)
        self._calendar: UserCalendar | None = None

    # ----------------------------------------------------------------- reads

    async def list(self, archived: bool) -> list[HabitResponse]:
        habits = await self.habits.list_for_user(self.user.id, archived)
        return await self.respond(habits)

    async def get(self, habit_id: uuid.UUID) -> HabitResponse:
        habit = await self.db.get(Habit, habit_id)
        return (await self.respond([self._check_owned_and_alive(habit)]))[0]

    async def calendar(self) -> UserCalendar:
        """The user's zone, week start and TODAY (cached for this request)."""
        if self._calendar is None:
            self._calendar = await SettingsService(self.db, self.user).calendar()
        return self._calendar

    async def respond(self, habits: list[Habit]) -> list[HabitResponse]:
        """
        Habits -> API responses WITH their stats (Phase 2). ONE stats query
        for the whole list, however many habits: never one query per habit
        (the "N+1" problem: 30 habits = 31 queries).
        """
        if not habits:
            return []
        calendar = await self.calendar()
        query = StatsQuery(user_id=self.user.id, today=calendar.today, week_start=calendar.week_start)
        all_stats = await StatsRepository(self.db).stats_for(query, [habit.id for habit in habits])
        return [
            HabitResponse.of(habit, HabitStats.of(habit, all_stats[habit.id], calendar.today)) for habit in habits
        ]

    # ---------------------------------------------------------------- writes

    async def put(
        self, habit_id: uuid.UUID, data: HabitPut, if_match: IfMatch | None = None
    ) -> tuple[HabitResponse, bool]:
        """
        Create or replace. Returns (the habit, True if it was created).
        Phase 4: with If-Match, only if the stored version is the one the
        client edited (app/core/http_cache.py); a new id never matches.
        """
        await self._check_start_date(data.start_date)
        values = self._column_values(data)

        habit = await self.habits.get_for_update(habit_id)
        if habit is None:
            check_if_match(if_match, None)
            habit = await self.habits.insert_if_absent(
                {
                    "id": habit_id,
                    "user_id": self.user.id,
                    **values,
                    "archived_at": clock.utc_now() if data.is_archived else None,
                }
            )
            if habit is not None:
                await save(self.db)
                return (await self.respond([habit]))[0], True
            # Lost the race: another request created this id a moment ago.
            # Lock ITS row and continue as a replace (see insert_if_absent).
            habit = await self.habits.get_for_update(habit_id)

        self._check_owned_by_me(habit)
        if habit.is_deleted:
            raise GoneError(DELETED_MESSAGE)
        check_if_match(if_match, habit.version)  # checked UNDER the row lock: no one can sneak in between

        self._apply(habit, values, data.is_archived)
        await save(self.db)
        return (await self.respond([habit]))[0], False

    async def patch(self, habit_id: uuid.UUID, data: HabitPatch, if_match: IfMatch | None = None) -> HabitResponse:
        habit = self._check_owned_and_alive(await self.habits.get_for_update(habit_id))
        check_if_match(if_match, habit.version)

        # Merge the sent fields into the stored habit, then validate the RESULT
        # as a whole habit, with exactly the rules a PUT gets.
        merged = put_values_of(habit) | data.model_dump(exclude_unset=True)
        try:
            full = HabitPut.model_validate(merged)
        except ValidationError as error:
            raise PatchValidationError("Some fields are invalid.", errors=self._describe(error))
        if full.start_date != habit.start_date:
            await self._check_start_date(full.start_date)

        self._apply(habit, self._column_values(full), full.is_archived)
        await save(self.db)
        return (await self.respond([habit]))[0]

    async def delete(self, habit_id: uuid.UUID, if_match: IfMatch | None = None) -> None:
        """
        A TOMBSTONE, not a DELETE: deleted_at is set and the version goes up,
        so devices that sync later learn about it (app/models/base.py).

        Deleting again is a no-op (204 again, no new version): the phone may
        retry a DELETE whose answer it never received. That's why If-Match is
        only checked while the habit is alive: the retry of a successful
        DELETE "If-Match: 12" must still say 204, not 412.
        """
        habit = await self.habits.get_for_update(habit_id)
        if habit is None or habit.user_id != self.user.id:
            raise NotFoundError(NOT_FOUND_MESSAGE)
        if not habit.is_deleted:
            check_if_match(if_match, habit.version)
            habit.deleted_at = clock.utc_now()
        await save(self.db)

    # --------------------------------------------------------------- helpers

    def _check_owned_by_me(self, habit: Habit) -> None:
        if habit.user_id != self.user.id:
            raise IdTakenError("This id is already in use. Generate a new UUID for a new habit.")

    def _check_owned_and_alive(self, habit: Habit | None) -> Habit:
        # Someone else's habit is a plain 404: we don't confirm it exists.
        if habit is None or habit.user_id != self.user.id:
            raise NotFoundError(NOT_FOUND_MESSAGE)
        if habit.is_deleted:
            raise GoneError(DELETED_MESSAGE)
        return habit

    async def _check_start_date(self, start_date: date) -> None:
        """
        "Not more than a year ahead" means ahead of the USER'S today, not the
        server's. At 01:00 on 1 December in Karachi, the server (UTC) is still
        on 30 November; a test pins exactly that moment.
        """
        today = (await self.calendar()).today
        latest = today + timedelta(days=MAX_DAYS_AHEAD)
        if not EARLIEST_START_DATE <= start_date <= latest:
            raise BusinessRuleError(
                f"startDate must be between {EARLIEST_START_DATE.isoformat()} and {latest.isoformat()}.",
                errors=[{"field": "startDate", "location": "body", "message": "Out of range."}],
            )

    @staticmethod
    def _column_values(data: HabitPut) -> dict:
        """The API shape -> the table's columns (the schedule becomes three columns)."""
        schedule = data.schedule
        return {
            "title": data.title,
            "description": data.description,
            "category": data.category,
            "schedule_kind": ScheduleKind(schedule.kind),
            "weekdays": schedule.weekdays if schedule.kind == "WEEKDAYS" else None,
            "weekly_target": schedule.times_per_week if schedule.kind == "WEEKLY_TARGET" else None,
            "target_per_day": data.target_per_day,
            "color": data.color,
            "icon": data.icon,
            "reminder_enabled": data.reminder_enabled,
            "reminder_time": data.reminder_time,
            "start_date": data.start_date,
        }

    @staticmethod
    def _apply(habit: Habit, values: dict, archived: bool) -> None:
        """
        Copy only the values that DIFFER. The version: Phase 1 bumped it here;
        since Phase 4 the before_flush hook gives a changed row the next number
        from the user's change counter (app/core/versions.py).
        """
        for column, value in values.items():
            if getattr(habit, column) != value:
                setattr(habit, column, value)
        if archived != habit.is_archived:
            # Keep the original archive time when it stays archived.
            habit.archived_at = clock.utc_now() if archived else None

    @staticmethod
    def _describe(error: ValidationError) -> list[dict]:
        """Pydantic errors -> our {"field", "location", "message"} list (no input echoed)."""
        results = []
        for raw in error.errors():
            # The schedule variant name ("WEEKDAYS") appears in the path; keep it, it helps.
            field = ".".join(str(part) for part in raw["loc"]) or None
            results.append(
                {"field": field, "location": "body", "message": raw["msg"].removeprefix("Value error, ")}
            )
        return results
