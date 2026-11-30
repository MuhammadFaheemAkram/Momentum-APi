"""
Request / response shapes for habits.

THE SCHEDULE IS A SEALED TYPE (a "discriminated union")
-------------------------------------------------------
Android already models it as a Kotlin sealed interface:

    sealed interface HabitFrequency {
        data object Daily : HabitFrequency
        data object Weekly : HabitFrequency
        data class CustomDays(val daysOfWeek: Set<Int>) : HabitFrequency
    }

The JSON does the same with a "kind" field that says which variant it is:

    {"kind": "DAILY"}
    {"kind": "WEEKDAYS", "weekdays": [1, 3, 5]}          Mon, Wed, Fri (ISO: 1 = Monday)
    {"kind": "WEEKLY_TARGET", "timesPerWeek": 3}         any 3 days of the week

Pydantic reads "kind" FIRST and then validates against that one variant
only (Field(discriminator="kind")). So the errors are precise ("weekdays:
field required") instead of three failed attempts, and a field from another
variant ({"kind": "DAILY", "weekdays": [1]}) is rejected, not ignored.
Kotlin: like kotlinx.serialization's polymorphic classDiscriminator.

PUT REPLACES, PATCH CHANGES
---------------------------
  PUT   /habits/{id}   the WHOLE habit (HabitPut). Missing optional fields
                       get their defaults. Creates the habit if the id is new.
  PATCH /habits/{id}   only the fields sent (HabitPatch). The RESULT is then
                       validated as a whole habit (app/services/habit_service.py),
                       so "reminderEnabled: true" on a habit without a
                       reminder time is caught even though the patch alone
                       looks fine.
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, ConfigDict, Field, StringConstraints, model_validator

from app.models import Habit, HabitCategory, ScheduleKind
from app.schemas.common import CamelModel, LocalTime

# ------------------------------------------------------------------ schedule

# 1 = Monday ... 7 = Sunday (ISO 8601, Python's date.isoweekday(), java.time's
# DayOfWeek.getValue()). iOS's Calendar counts 1 = SUNDAY, so the iOS app maps.
IsoWeekday = Annotated[int, Field(ge=1, le=7)]


def sorted_unique(days: list[int]) -> list[int]:
    """[5, 1, 3, 1] -> [1, 3, 5]: one spelling per set, so "no change" compares equal."""
    return sorted(set(days))


class DailySchedule(CamelModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["DAILY"]


class WeekdaysSchedule(CamelModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["WEEKDAYS"]
    weekdays: Annotated[list[IsoWeekday], Field(min_length=1, max_length=7), AfterValidator(sorted_unique)] = Field(
        examples=[[1, 3, 5]]
    )


class WeeklyTargetSchedule(CamelModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["WEEKLY_TARGET"]
    times_per_week: int = Field(ge=1, le=7, examples=[3])


Schedule = Annotated[
    DailySchedule | WeekdaysSchedule | WeeklyTargetSchedule,
    Field(discriminator="kind"),
]


def schedule_of(habit: Habit) -> DailySchedule | WeekdaysSchedule | WeeklyTargetSchedule:
    """Three database columns -> the one API object."""
    if habit.schedule_kind == ScheduleKind.WEEKDAYS:
        return WeekdaysSchedule(kind="WEEKDAYS", weekdays=list(habit.weekdays or []))
    if habit.schedule_kind == ScheduleKind.WEEKLY_TARGET:
        return WeeklyTargetSchedule(kind="WEEKLY_TARGET", times_per_week=habit.weekly_target or 1)
    return DailySchedule(kind="DAILY")


# ------------------------------------------------------------------ fields

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
# "#4caf50" -> "#4CAF50": one spelling, for the same reason as sorted_unique.
Color = Annotated[
    str,
    StringConstraints(pattern=r"^#[0-9A-Fa-f]{6}$"),
    AfterValidator(str.upper),
]
# A short key each app maps to its own icon set: "water_drop", "drop.fill".
Icon = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]


# ------------------------------------------------------------------ requests


class HabitPut(CamelModel):
    """Body of PUT /habits/{id}: the whole habit. The id is in the URL, never here."""

    model_config = ConfigDict(extra="forbid")

    title: Title = Field(examples=["Drink water"])
    description: Description = ""
    category: HabitCategory = Field(examples=[HabitCategory.HEALTH])
    schedule: Schedule
    target_per_day: int = Field(default=1, ge=1, le=100, description="Times per day that count as done.")
    color: Color | None = Field(default=None, examples=["#4CAF50"])
    icon: Icon | None = Field(default=None, examples=["water_drop"])
    reminder_enabled: bool = False
    reminder_time: LocalTime | None = Field(default=None, examples=["07:30"])
    start_date: date = Field(description="The first LOCAL date the habit counts from (YYYY-MM-DD).")
    is_archived: bool = False

    @model_validator(mode="after")
    def reminder_needs_a_time(self) -> "HabitPut":
        # A rule across TWO fields: a field validator only sees one.
        if self.reminder_enabled and self.reminder_time is None:
            raise ValueError("reminderTime is required when reminderEnabled is true")
        return self


class HabitPatch(CamelModel):
    """
    Body of PATCH /habits/{id}. Every field is optional; only the ones SENT
    change (model_dump(exclude_unset=True) tells "not sent" from "sent null").
    `schedule` is replaced as a whole object. `reminderTime: null` clears it.
    """

    model_config = ConfigDict(extra="forbid")

    title: Title | None = None
    description: Description | None = None
    category: HabitCategory | None = None
    schedule: Schedule | None = None
    target_per_day: int | None = Field(default=None, ge=1, le=100)
    color: Color | None = None
    icon: Icon | None = None
    reminder_enabled: bool | None = None
    reminder_time: LocalTime | None = None
    start_date: date | None = None
    is_archived: bool | None = None


def put_values_of(habit: Habit) -> dict:
    """A stored habit as HabitPut input: PATCH merges its changes into this."""
    return {
        "title": habit.title,
        "description": habit.description,
        "category": habit.category,
        "schedule": schedule_of(habit).model_dump(),
        "target_per_day": habit.target_per_day,
        "color": habit.color,
        "icon": habit.icon,
        "reminder_enabled": habit.reminder_enabled,
        "reminder_time": habit.reminder_time,
        "start_date": habit.start_date,
        "is_archived": habit.is_archived,
    }


# ------------------------------------------------------------------ response


class HabitResponse(CamelModel):
    """
    A habit as the API returns it. No streak or rate yet: those are DERIVED
    from check-ins and arrive in Phase 2 (never stored on the habit).
    """

    id: uuid.UUID
    title: str
    description: str
    category: HabitCategory
    schedule: Schedule
    target_per_day: int
    color: str | None
    icon: str | None
    reminder_enabled: bool
    reminder_time: LocalTime | None
    start_date: date
    is_archived: bool
    archived_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, habit: Habit) -> "HabitResponse":
        """
        Built by hand because `schedule` doesn't exist on the model (it's
        three columns). Everything else is copied by name.
        """
        return cls(
            id=habit.id,
            title=habit.title,
            description=habit.description,
            category=habit.category,
            schedule=schedule_of(habit),
            target_per_day=habit.target_per_day,
            color=habit.color,
            icon=habit.icon,
            reminder_enabled=habit.reminder_enabled,
            reminder_time=habit.reminder_time,
            start_date=habit.start_date,
            is_archived=habit.is_archived,
            archived_at=habit.archived_at,
            version=habit.version,
            created_at=habit.created_at,
            updated_at=habit.updated_at,
        )
