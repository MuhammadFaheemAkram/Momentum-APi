"""
Building blocks shared by all schemas.

CamelModel and TimeZoneName are carried over from Evently. LocalTime is new:
Momentum sends wall-clock times ("07:30") in several places.
"""

from datetime import time
from typing import Annotated
from zoneinfo import available_timezones

from pydantic import AfterValidator, BaseModel, ConfigDict, PlainSerializer, StringConstraints
from pydantic.alias_generators import to_camel


class CamelModel(BaseModel):
    """
    snake_case in Python (`start_date`), camelCase in JSON (`startDate`), the
    same keys the Android DTOs use. Converted automatically in both directions.

      from_attributes=True  -> can be built straight from a SQLAlchemy object
      populate_by_name=True -> snake_case input also accepted (handy in tests)
    """

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


# Loaded once: the set of IANA names this Python knows ("Asia/Karachi", ...).
KNOWN_TIME_ZONES = available_timezones()


def check_time_zone(value: str) -> str:
    if value not in KNOWN_TIME_ZONES:
        raise ValueError("Unknown time zone. Use an IANA name such as Asia/Karachi or Europe/London")
    return value


TimeZoneName = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64), AfterValidator(check_time_zone)]


def check_wall_clock_time(value: time) -> time:
    """
    A LOCAL time is hours and minutes, nothing else:
      - no seconds: a reminder "at 07:30:15" is noise, and two devices
        rounding differently would make a fake "change"
      - no zone: "07:30+05:00" mixes an instant into a wall-clock time; the
        zone comes from /settings, once, for everything
    """
    if value.tzinfo is not None:
        raise ValueError("Send a local time without a time zone, e.g. 07:30")
    if value.second != 0 or value.microsecond != 0:
        raise ValueError("Use hours and minutes only, e.g. 07:30")
    return value


# In: "07:30" (or "07:30:00"). Out: always "07:30".
# PlainSerializer replaces Pydantic's default output ("07:30:00").
LocalTime = Annotated[
    time,
    AfterValidator(check_wall_clock_time),
    PlainSerializer(lambda value: value.strftime("%H:%M"), return_type=str),
]
