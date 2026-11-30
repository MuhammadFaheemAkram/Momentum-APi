"""
app/core/local_time.py: instants -> local dates, and local times -> instants,
including both daylight-saving traps. Pure functions, no database.

Europe/Berlin's clock changes used below:
  2027-03-28  02:00 -> 03:00   (spring forward: 02:00-02:59 never happens)
  2027-10-31  03:00 -> 02:00   (fall back: 02:00-02:59 happens twice)
Asia/Karachi is UTC+5 all year.
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.core.local_time import LocalTimeKind, day_length, local_date_of, local_moment, local_today


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def test_the_same_instant_is_a_different_day_in_different_places():
    instant = utc("2026-11-30T19:30:00")

    assert local_date_of(instant, "Asia/Karachi") == date(2026, 12, 1)  # 00:30 there
    assert local_date_of(instant, "UTC") == date(2026, 11, 30)
    assert local_date_of(instant, "America/New_York") == date(2026, 11, 30)  # 14:30 there


def test_a_naive_datetime_is_refused():
    with pytest.raises(ValueError):
        local_date_of(datetime(2026, 11, 30, 19, 30), "Asia/Karachi")


def test_local_today_uses_the_clock_and_the_zone(frozen_clock):
    frozen_clock.set("2026-11-30T20:00:00Z")

    assert local_today("UTC") == date(2026, 11, 30)
    assert local_today("Asia/Karachi") == date(2026, 12, 1)
    assert local_today("Pacific/Honolulu") == date(2026, 11, 30)  # 10:00 there


def test_a_normal_local_time():
    moment = local_moment(date(2027, 7, 1), time(7, 30), "Europe/Berlin")

    assert moment.kind == LocalTimeKind.NORMAL
    assert moment.utc == utc("2027-07-01T05:30:00")  # summer time, UTC+2


def test_a_time_inside_the_spring_gap_moves_forward():
    """02:30 doesn't exist on 28 March 2027 in Berlin: the reminder fires at 03:30."""
    moment = local_moment(date(2027, 3, 28), time(2, 30), "Europe/Berlin")

    assert moment.kind == LocalTimeKind.SKIPPED
    assert moment.utc == utc("2027-03-28T01:30:00")
    berlin_wall_clock = moment.utc.astimezone(ZoneInfo("Europe/Berlin"))
    assert (berlin_wall_clock.hour, berlin_wall_clock.minute) == (3, 30)
    assert berlin_wall_clock.date() == date(2027, 3, 28)  # still the same day


def test_a_time_inside_the_autumn_fold_is_the_first_one():
    """02:30 happens twice on 31 October 2027 in Berlin: we pick the first (summer time)."""
    moment = local_moment(date(2027, 10, 31), time(2, 30), "Europe/Berlin")

    assert moment.kind == LocalTimeKind.REPEATED
    assert moment.utc == utc("2027-10-31T00:30:00")  # 02:30 at UTC+2, not 01:30 UTC


def test_the_times_right_next_to_a_change_are_normal():
    assert local_moment(date(2027, 3, 28), time(1, 59), "Europe/Berlin").kind == LocalTimeKind.NORMAL
    assert local_moment(date(2027, 3, 28), time(3, 0), "Europe/Berlin").kind == LocalTimeKind.NORMAL
    assert local_moment(date(2027, 10, 31), time(3, 0), "Europe/Berlin").kind == LocalTimeKind.NORMAL


def test_days_are_not_always_24_hours():
    assert day_length(date(2027, 3, 28), "Europe/Berlin") == timedelta(hours=23)
    assert day_length(date(2027, 10, 31), "Europe/Berlin") == timedelta(hours=25)
    assert day_length(date(2027, 3, 28), "Asia/Karachi") == timedelta(hours=24)
    # The US changes on other dates (14 March 2027): a habit app with users
    # in both places can't hard-code "the DST weekend".
    assert day_length(date(2027, 3, 14), "America/New_York") == timedelta(hours=23)
