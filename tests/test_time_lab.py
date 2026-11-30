"""
The TIME LAB: both apps' date bugs reproduced, next to the API's answer.
(Explanations in app/lab/time_lab.py.) These tests are the evidence for the
fixes the apps get in their integration phases.
"""

from datetime import UTC, date, datetime

from app.lab import time_lab

LAB = "/lab/time"


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


# ------------------------------------------------------------ 1. Android: the UTC day


def test_android_saves_a_karachi_morning_on_yesterday():
    """03:00 on 1 Dec in Karachi is 22:00 on 30 Nov in UTC: Android ticks 30 Nov."""
    report = time_lab.check_in_report(utc("2026-11-30T22:00:00"), "Asia/Karachi", "Asia/Karachi")

    assert report.correct_day == date(2026, 12, 1)
    assert report.android_day == date(2026, 11, 30)  # WRONG


def test_android_saves_a_new_york_evening_on_tomorrow():
    """20:00 on 30 Nov in New York is 01:00 on 1 Dec in UTC: Android ticks 1 Dec."""
    report = time_lab.check_in_report(utc("2026-12-01T01:00:00"), "America/New_York", "America/New_York")

    assert report.correct_day == date(2026, 11, 30)
    assert report.android_day == date(2026, 12, 1)  # WRONG


def test_android_is_right_only_when_the_local_day_matches_utc():
    report = time_lab.check_in_report(utc("2026-12-01T10:00:00"), "Asia/Karachi", "Asia/Karachi")

    assert report.android_day == report.correct_day == date(2026, 12, 1)


def test_how_many_hours_a_day_android_is_wrong_in_karachi():
    """Every local hour of 1 Dec, checked: the first 5 (00:00-04:59) land on 30 Nov."""
    wrong_hours = []
    for hour in range(24):
        instant = datetime(2026, 12, 1, hour, 30, tzinfo=time_lab.zone("Asia/Karachi"))
        report = time_lab.check_in_report(instant, "Asia/Karachi", "Asia/Karachi")
        if report.android_day != report.correct_day:
            wrong_hours.append(hour)

    assert wrong_hours == [0, 1, 2, 3, 4]


# ------------------------------------------------------------ 2. iOS: a day stored as an instant


def test_ios_is_fine_while_the_phone_stays_home():
    report = time_lab.check_in_report(utc("2026-12-01T05:00:00"), "Asia/Karachi", "Asia/Karachi")

    assert report.ios_day_shown_later == date(2026, 12, 1)
    assert report.ios_today_lookup_finds_it is True


def test_ios_moves_the_check_in_a_day_back_after_flying_west():
    """Stored: 1 Dec 00:00 Karachi = 30 Nov 19:00 UTC, which London shows as 30 November."""
    report = time_lab.check_in_report(utc("2026-12-01T05:00:00"), "Asia/Karachi", "Europe/London")

    assert report.ios_stored_instant == utc("2026-11-30T19:00:00")
    assert report.ios_day_shown_later == date(2026, 11, 30)  # WRONG


def test_even_one_hour_west_moves_it_back():
    """Dubai is only 1 hour behind Karachi, but 30 Nov 19:00 UTC is 23:00 on 30 Nov there."""
    report = time_lab.check_in_report(utc("2026-12-01T05:00:00"), "Asia/Karachi", "Asia/Dubai")

    assert report.ios_day_shown_later == date(2026, 11, 30)  # WRONG


def test_ios_cant_find_todays_check_in_after_flying_east():
    """In Tokyo the DAY looks right, but == against Tokyo's midnight fails: "not done today"."""
    report = time_lab.check_in_report(utc("2026-12-01T05:00:00"), "Asia/Karachi", "Asia/Tokyo")

    assert report.ios_day_shown_later == date(2026, 12, 1)
    assert report.ios_today_lookup_finds_it is False  # WRONG


# ------------------------------------------------------------ 3. counting days by seconds


def test_counting_days_in_seconds_loses_the_spring_day():
    assert time_lab.naive_days_between(date(2027, 3, 28), date(2027, 3, 29), "Europe/Berlin") == 0  # WRONG
    assert time_lab.naive_days_between(date(2027, 3, 27), date(2027, 3, 30), "Europe/Berlin") == 2  # WRONG (3)
    assert (date(2027, 3, 30) - date(2027, 3, 27)).days == 3  # calendar dates: right


# ------------------------------------------------------------ 4. a fixed offset


def test_a_winter_offset_fires_an_hour_late_in_summer():
    report = time_lab.reminder_report(date(2027, 7, 1), time_of("07:30"), "Europe/Berlin", date(2027, 1, 10))

    assert report.correct_wall_clock.strftime("%H:%M") == "07:30"
    assert report.fixed_offset_wall_clock.strftime("%H:%M") == "08:30"  # WRONG


def time_of(text: str):
    return datetime.strptime(text, "%H:%M").time()


# ------------------------------------------------------------ the endpoints


async def test_check_in_endpoint(client):
    response = await client.get(
        f"{LAB}/check-in",
        params={"at": "2026-12-01T05:00:00Z", "zone": "Asia/Karachi", "laterZone": "Europe/London"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["correctDay"] == body["apiLocalDate"] == "2026-12-01"
    assert body["localTime"] == "2026-12-01T10:00:00+05:00"
    assert body["android"] == {"epochDay": 20788, "day": "2026-12-01", "correct": True}
    assert body["ios"]["laterZone"] == "Europe/London"
    assert body["ios"]["dayShownLater"] == "2026-11-30"
    assert body["ios"]["correct"] is False


async def test_reminder_endpoint_with_a_fixed_offset(client):
    params = {"day": "2027-07-01", "at": "07:30", "zone": "Europe/Berlin", "offsetTakenOn": "2027-01-10"}
    body = (await client.get(f"{LAB}/reminder", params=params)).json()

    assert body["fixedOffsetWallClock"] == "2027-07-01T08:30:00+02:00"
    assert body["fixedOffsetIsWrong"] is True


async def test_check_in_endpoint_needs_an_instant(client):
    response = await client.get(f"{LAB}/check-in", params={"at": "2026-12-01T05:00:00", "zone": "Asia/Karachi"})

    assert response.status_code == 422


async def test_reminder_endpoint_on_dst_nights(client):
    spring = (
        await client.get(f"{LAB}/reminder", params={"day": "2027-03-28", "at": "02:30", "zone": "Europe/Berlin"})
    ).json()
    autumn = (
        await client.get(f"{LAB}/reminder", params={"day": "2027-10-31", "at": "02:30", "zone": "Europe/Berlin"})
    ).json()

    assert spring["kind"] == "SKIPPED"
    assert spring["correctWallClock"] == "2027-03-28T03:30:00+02:00"
    assert autumn["kind"] == "REPEATED"
    assert autumn["correctUtc"] == "2027-10-31T00:30:00Z"


async def test_day_length_endpoint(client):
    body = (await client.get(f"{LAB}/day-length", params={"day": "2027-03-28", "zone": "Europe/Berlin"})).json()

    assert body["hours"] == 23
    assert (body["calendarDaysToNextDay"], body["naiveDaysToNextDay"]) == (1, 0)


async def test_unknown_zone_is_422(client):
    response = await client.get(f"{LAB}/day-length", params={"day": "2027-03-28", "zone": "Mars/Base"})

    assert response.status_code == 422
