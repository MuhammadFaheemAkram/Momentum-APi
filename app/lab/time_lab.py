"""
THE TIME LAB: both apps' date bugs, reproduced in Python, next to the fix.

Every function marked BUGGY copies what one of the apps does TODAY (read in
their code on 2026-11-30). They exist only so tests and /lab/time/... can
show the wrong answer beside the right one. Nothing else may call them.

1. ANDROID: "TODAY" IS THE UTC DAY
   core/common/AppClock.kt:
       fun todayEpochDay(): Long = currentTimeMillis() / MILLIS_PER_DAY
   Milliseconds since 1970-01-01 00:00 UTC, divided into 24-hour blocks:
   that counts UTC days. For anyone not in UTC, the day changes at the
   wrong hour:
     Karachi (UTC+5)    03:00 on 1 Dec -> still 30 Nov in UTC -> ticked on 30 Nov
     New York (UTC-5)   20:00 on 30 Nov -> already 1 Dec in UTC -> ticked on 1 Dec
   So a Karachi user's morning check-ins land on yesterday for 5 hours a day.

2. iOS: A DAY STORED AS AN INSTANT
   Data/Repository/SwiftDataCompletionRepository.swift:
       let day = clock.calendar.startOfDay(for: date)    // stored, and compared with ==
   startOfDay returns an INSTANT: "1 Dec 00:00 in Karachi" = 30 Nov 19:00 UTC.
   It's correct as long as the phone never changes zone. After a flight:
     WEST (Dubai, London)  30 Nov 19:00 UTC is still 30 November there: the
                           check-in moved a day back
     EAST (Tokyo)          it shows as 1 December (04:00), but "did I do it
                           today?" compares == with TOKYO's midnight (30 Nov
                           15:00 UTC), not the stored 19:00 UTC: it answers no
   Daylight saving shifts the instants by an hour too, with the same effect.

3. "A DAY = 86,400 SECONDS"
   Divide the time between two midnights by 86,400 to count days, and the
   night the clocks jump forward (a 23-hour day) counts as ZERO days. iOS's
   Calendar.dateComponents([.day]) and Python's date subtraction count
   calendar days and are safe. The lab shows the naive version failing.

4. A FIXED UTC OFFSET FOR A REMINDER
   Store "07:30 at +01:00" in winter and the reminder fires at 08:30 all summer.
   The fix stores a wall-clock time + an IANA zone and converts per day
   (app/core/local_time.py, local_moment).

THE API'S RULE: a habit day is a DATE ("2026-12-01") in the user's zone.
A date has no time and no zone, so it can't drift.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from app.core.local_time import LocalTimeKind, local_date_of, local_moment, zone

MILLIS_PER_DAY = 86_400_000
UNIX_EPOCH = date(1970, 1, 1)


# --------------------------------------------------------------- 1. Android


def android_today_epoch_day(instant: datetime) -> int:
    """BUGGY (Android today): currentTimeMillis() / MILLIS_PER_DAY."""
    millis = int(instant.timestamp() * 1000)
    return millis // MILLIS_PER_DAY


def epoch_day_to_date(epoch_day: int) -> date:
    """LocalDate.ofEpochDay(n): day number n since 1970-01-01."""
    return UNIX_EPOCH + timedelta(days=epoch_day)


# ------------------------------------------------------------------- 2. iOS


def ios_start_of_day(instant: datetime, phone_zone: str) -> datetime:
    """BUGGY to STORE (iOS today): Calendar.current.startOfDay(for:), an instant in UTC."""
    local_day = local_date_of(instant, phone_zone)
    return local_moment(local_day, time(0, 0), phone_zone).utc


def ios_day_shown(stored_instant: datetime, viewing_zone: str) -> date:
    """Which day the iOS app shows for a stored startOfDay instant, after moving to `viewing_zone`."""
    return local_date_of(stored_instant, viewing_zone)


def ios_today_lookup_finds_it(stored_instant: datetime, day: date, viewing_zone: str) -> bool:
    """
    isCompleted(on: today) compares `stored == startOfDay(today)` with the
    CURRENT zone's midnight. True only if both midnights are the same instant.
    """
    return stored_instant == local_moment(day, time(0, 0), viewing_zone).utc


# ------------------------------------------------------- 3. days by seconds


def naive_days_between(start: date, end: date, time_zone: str) -> int:
    """BUGGY: (midnight to midnight, in seconds) // 86,400."""
    start_instant = local_moment(start, time(0, 0), time_zone).utc
    end_instant = local_moment(end, time(0, 0), time_zone).utc
    return int((end_instant - start_instant).total_seconds() // 86_400)


# ---------------------------------------------- 4. a reminder at a fixed offset


def fixed_offset_reminder(day: date, at: time, time_zone: str, offset_taken_on: date) -> datetime:
    """
    BUGGY: the offset is read ONCE (on `offset_taken_on`, e.g. the day the
    user set the reminder) and reused on every later day.
    """
    offset = datetime.combine(offset_taken_on, time(12, 0), tzinfo=zone(time_zone)).utcoffset()
    return (datetime.combine(day, at) - offset).replace(tzinfo=UTC)


# ------------------------------------------------------------- the lab's report


@dataclass(frozen=True)
class CheckInReport:
    local_time: datetime  # the moment, on the phone's wall clock
    correct_day: date
    android_epoch_day: int
    android_day: date
    ios_stored_instant: datetime
    ios_day_shown_later: date
    ios_today_lookup_finds_it: bool


def check_in_report(instant: datetime, phone_zone: str, later_zone: str) -> CheckInReport:
    """One check-in at `instant`, by a phone in `phone_zone`, looked at later in `later_zone`."""
    correct_day = local_date_of(instant, phone_zone)
    epoch_day = android_today_epoch_day(instant)
    stored = ios_start_of_day(instant, phone_zone)
    return CheckInReport(
        local_time=instant.astimezone(zone(phone_zone)),
        correct_day=correct_day,
        android_epoch_day=epoch_day,
        android_day=epoch_day_to_date(epoch_day),
        ios_stored_instant=stored,
        ios_day_shown_later=ios_day_shown(stored, later_zone),
        ios_today_lookup_finds_it=ios_today_lookup_finds_it(stored, correct_day, later_zone),
    )


@dataclass(frozen=True)
class ReminderReport:
    kind: LocalTimeKind
    correct_utc: datetime
    correct_wall_clock: datetime  # what the user's clock shows when it fires
    fixed_offset_utc: datetime
    fixed_offset_wall_clock: datetime


def reminder_report(day: date, at: time, time_zone: str, offset_taken_on: date) -> ReminderReport:
    tz = zone(time_zone)
    correct = local_moment(day, at, time_zone)
    naive = fixed_offset_reminder(day, at, time_zone, offset_taken_on)
    return ReminderReport(
        kind=correct.kind,
        correct_utc=correct.utc,
        correct_wall_clock=correct.utc.astimezone(tz),
        fixed_offset_utc=naive,
        fixed_offset_wall_clock=naive.astimezone(tz),
    )
