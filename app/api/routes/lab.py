"""
THE TIME LAB (development only, LAB_ENABLED=true): the apps' date bugs, live.

    GET /lab/time/check-in    one check-in: the day Android saves, the day iOS
                              shows after a flight, and the API's answer
    GET /lab/time/reminder    a daily reminder on a DST night: correct vs a fixed offset
    GET /lab/time/day-length  how long a local day really is, and the
                              "86,400 seconds" count that gets it wrong

The explanations are in app/lab/time_lab.py. Try the examples in each
endpoint's description in Swagger (/docs, "Lab" section).
"""

from datetime import date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Query

from app.core.exceptions import BusinessRuleError
from app.core.local_time import LocalTimeKind, day_length
from app.lab import time_lab
from app.schemas.common import CamelModel, TimeZoneName

router = APIRouter(prefix="/lab/time", tags=["Lab"])

Zone = Annotated[TimeZoneName, Query()]


class AndroidResult(CamelModel):
    epoch_day: int
    day: date
    correct: bool


class IosResult(CamelModel):
    stored_instant: datetime
    later_zone: str
    day_shown_later: date
    today_lookup_finds_it: bool
    correct: bool


class CheckInLabResponse(CamelModel):
    at: datetime
    phone_zone: str
    local_time: datetime
    correct_day: date
    android: AndroidResult
    ios: IosResult
    api_local_date: date


@router.get("/check-in", response_model=CheckInLabResponse)
async def check_in_lab(
    at: datetime,
    zone: Zone,
    # alias: query parameters aren't converted to camelCase like JSON bodies
    # are (CamelModel), so the URL name is given explicitly.
    later_zone: Annotated[TimeZoneName | None, Query(alias="laterZone")] = None,
):
    """
    A check-in at instant `at` (with its offset, e.g. `2026-11-30T22:00:00Z`)
    on a phone in `zone`; the iOS copy is looked at later in `laterZone`
    (default: the same zone).

    Examples:
    - `at=2026-11-30T22:00:00Z&zone=Asia/Karachi` (03:00 on 1 Dec there): Android saves 30 Nov
    - `at=2026-12-01T05:00:00Z&zone=Asia/Karachi&laterZone=Europe/London`: iOS shows 30 Nov in London
    - `at=2026-12-01T05:00:00Z&zone=Asia/Karachi&laterZone=Asia/Tokyo`: iOS can't find today's check-in
    """
    if at.tzinfo is None:
        raise BusinessRuleError("`at` needs an offset or Z, e.g. 2026-11-30T22:00:00Z.")
    later = later_zone or zone
    report = time_lab.check_in_report(at, zone, later)
    return CheckInLabResponse(
        at=at,
        phone_zone=zone,
        local_time=report.local_time,
        correct_day=report.correct_day,
        android=AndroidResult(
            epoch_day=report.android_epoch_day,
            day=report.android_day,
            correct=report.android_day == report.correct_day,
        ),
        ios=IosResult(
            stored_instant=report.ios_stored_instant,
            later_zone=later,
            day_shown_later=report.ios_day_shown_later,
            today_lookup_finds_it=report.ios_today_lookup_finds_it,
            correct=report.ios_day_shown_later == report.correct_day and report.ios_today_lookup_finds_it,
        ),
        api_local_date=report.correct_day,
    )


class ReminderLabResponse(CamelModel):
    day: date
    time: str
    zone: str
    kind: LocalTimeKind
    correct_utc: datetime
    correct_wall_clock: datetime
    fixed_offset_utc: datetime
    fixed_offset_wall_clock: datetime
    fixed_offset_is_wrong: bool


@router.get("/reminder", response_model=ReminderLabResponse)
async def reminder_lab(
    day: date,
    at: time,
    zone: Zone,
    offset_taken_on: Annotated[date | None, Query(alias="offsetTakenOn")] = None,
):
    """
    A daily reminder at local time `at` on `day`. The "fixed offset" version
    read the zone's offset once, on `offsetTakenOn` (default: 60 days earlier).

    Examples (Europe/Berlin):
    - `day=2027-03-28&at=02:30`: 02:30 doesn't exist that night -> SKIPPED, fires 03:30
    - `day=2027-10-31&at=02:30`: 02:30 happens twice -> REPEATED, fires once (the first)
    - `day=2027-07-01&at=07:30&offsetTakenOn=2027-01-10`: the winter offset fires at 08:30 in summer
    """
    if at.tzinfo is not None or at.second or at.microsecond:
        raise BusinessRuleError("`at` is a local time like 07:30, without seconds or an offset.")
    taken_on = offset_taken_on or day - timedelta(days=60)
    report = time_lab.reminder_report(day, at, zone, taken_on)
    return ReminderLabResponse(
        day=day,
        time=at.strftime("%H:%M"),
        zone=zone,
        kind=report.kind,
        correct_utc=report.correct_utc,
        correct_wall_clock=report.correct_wall_clock,
        fixed_offset_utc=report.fixed_offset_utc,
        fixed_offset_wall_clock=report.fixed_offset_wall_clock,
        fixed_offset_is_wrong=report.fixed_offset_utc != report.correct_utc,
    )


class DayLengthLabResponse(CamelModel):
    day: date
    zone: str
    hours: float
    calendar_days_to_next_day: int
    naive_days_to_next_day: int


@router.get("/day-length", response_model=DayLengthLabResponse)
async def day_length_lab(day: date, zone: Zone):
    """
    How long `day` lasts in `zone`, and how many days "midnight to the next
    midnight, divided by 86,400 seconds" counts (it should always be 1).

    Examples: `day=2027-03-28&zone=Europe/Berlin` (23 h: counts 0) ·
    `day=2027-10-31&zone=Europe/Berlin` (25 h) · `day=2027-03-28&zone=Asia/Karachi` (24 h, no DST)
    """
    next_day = day + timedelta(days=1)
    return DayLengthLabResponse(
        day=day,
        zone=zone,
        hours=day_length(day, zone).total_seconds() / 3600,
        calendar_days_to_next_day=(next_day - day).days,
        naive_days_to_next_day=time_lab.naive_days_between(day, next_day, zone),
    )
