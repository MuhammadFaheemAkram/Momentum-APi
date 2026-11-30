"""
LOCAL TIME: turning moments into the user's calendar, correctly.

Two kinds of time, and Momentum needs both:

    an INSTANT    "when did it happen?"     2026-11-30T19:30:00Z     TIMESTAMPTZ, always UTC
    a LOCAL DATE  "which day of MY life?"   2026-12-01 (in Karachi)  DATE, no time zone at all

A habit day is a LOCAL DATE. "I meditated on 1 December" stays true when I
fly to London, when the clocks change, and when the server is in Virginia.
The bugs in both apps (see app/lab/time_lab.py) come from storing a habit
day as an INSTANT, or from deriving the day in the wrong zone.

THE RULE IN THIS API
--------------------
  - the client sends local dates as "YYYY-MM-DD" (never an instant for a day)
  - when the SERVER needs "today" (default start date, "due today", the 21:00
    summary), it uses: clock.utc_now() + the user's IANA zone from /settings
  - an IANA name ("Asia/Karachi"), never an offset ("+05:00"): an offset can't
    know that Berlin is +01:00 in winter and +02:00 in summer

DST: TWO KINDS OF "IMPOSSIBLE" LOCAL TIMES
------------------------------------------
Europe/Berlin, 28 March 2027: at 02:00 the clocks jump to 03:00.
    02:30 that night NEVER HAPPENS (a "gap").
Europe/Berlin, 31 October 2027: at 03:00 the clocks go back to 02:00.
    02:30 that night happens TWICE (a "fold").
A reminder "every day at 02:30" must still fire exactly once on both days.
Our choice (the same one as iOS's Calendar and java.time's ZonedDateTime):
    gap  -> move FORWARD by the gap's length (02:30 -> 03:30)
    fold -> the FIRST of the two (02:30 summer time)

Android analogy: java.time. LocalDate ~ datetime.date, ZoneId ~ ZoneInfo,
ZonedDateTime.of(date, time, zone) ~ local_moment() below.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from functools import lru_cache
from zoneinfo import ZoneInfo

from app.core import clock


@lru_cache(maxsize=512)
def zone(name: str) -> ZoneInfo:
    """
    A ZoneInfo by IANA name. ZoneInfo already caches, but lru_cache makes the
    lookup one dict access. Names are validated before they get here
    (app/schemas/common.py, TimeZoneName).
    """
    return ZoneInfo(name)


def local_date_of(instant: datetime, time_zone: str) -> date:
    """
    Which calendar day `instant` falls on, for someone living in `time_zone`.

        local_date_of(2026-11-30T19:30Z, "Asia/Karachi")      -> 2026-12-01 (00:30 there)
        local_date_of(2026-11-30T19:30Z, "America/New_York")  -> 2026-11-30 (14:30 there)
    """
    if instant.tzinfo is None:
        # A naive datetime has no meaning as an instant. Refuse it instead of guessing.
        raise ValueError("local_date_of needs an aware datetime (with a time zone).")
    return instant.astimezone(zone(time_zone)).date()


def local_today(time_zone: str) -> date:
    """TODAY for this user: the server's clock, seen from the user's zone."""
    return local_date_of(clock.utc_now(), time_zone)


class LocalTimeKind(StrEnum):
    NORMAL = "NORMAL"  # the local time happens exactly once that day
    SKIPPED = "SKIPPED"  # in a DST gap: moved forward to a time that exists
    REPEATED = "REPEATED"  # in a DST fold: the FIRST occurrence was chosen


@dataclass(frozen=True)
class LocalMoment:
    utc: datetime  # the real instant, in UTC
    kind: LocalTimeKind


def local_moment(day: date, at: time, time_zone: str) -> LocalMoment:
    """
    "On `day` at `at`, in `time_zone`" -> the real instant (UTC).
    Used for reminders and the daily summary (Phase 7), and by the time lab.

    HOW PYTHON SEES THE TWO PROBLEM CASES
    `fold` is Python's flag for "which of two identical wall-clock times":
    fold=0 = the first, fold=1 = the second (PEP 495).
      - fold: fold=0 and fold=1 give DIFFERENT offsets (summer, then winter time)
      - gap:  the time doesn't exist; converting to UTC and back gives a
              different wall-clock time than the one we asked for
    """
    tz = zone(time_zone)
    wall_clock = datetime.combine(day, at)
    first = wall_clock.replace(tzinfo=tz, fold=0)
    second = wall_clock.replace(tzinfo=tz, fold=1)

    # GAP. For a time that doesn't exist, Python (fold=0) uses the offset from
    # BEFORE the jump: 02:30 +01:00 = 01:30 UTC = 03:30 summer time. That is
    # exactly "move forward by the gap", so we keep its UTC value.
    round_trip = first.astimezone(UTC).astimezone(tz).replace(tzinfo=None)
    if round_trip != wall_clock:
        return LocalMoment(utc=first.astimezone(UTC), kind=LocalTimeKind.SKIPPED)

    # FOLD. Both readings exist; take the first one.
    if first.utcoffset() != second.utcoffset():
        return LocalMoment(utc=first.astimezone(UTC), kind=LocalTimeKind.REPEATED)

    return LocalMoment(utc=first.astimezone(UTC), kind=LocalTimeKind.NORMAL)


def day_length(day: date, time_zone: str) -> timedelta:
    """
    How long `day` really lasts in `time_zone`: usually 24 h, 23 h on the
    night the clocks jump forward, 25 h when they go back. Code that assumes
    "a day = 86,400 seconds" breaks twice a year (the time lab shows how).
    """
    start = local_moment(day, time(0, 0), time_zone).utc
    end = local_moment(day + timedelta(days=1), time(0, 0), time_zone).utc
    return end - start
