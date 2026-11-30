"""GET / PATCH /api/v1/settings: the account settings every device shares."""

from datetime import datetime

from pydantic import ConfigDict, Field

from app.schemas.common import CamelModel, LocalTime, TimeZoneName


class SettingsResponse(CamelModel):
    time_zone: str
    week_start: int = Field(description="ISO weekday the week begins on: 1 = Monday ... 7 = Sunday.")
    notifications_enabled: bool
    daily_summary_enabled: bool
    daily_summary_time: LocalTime
    # Goes up on every real change; Phase 4's sync uses it.
    version: int
    updated_at: datetime


class SettingsUpdate(CamelModel):
    """
    Only the fields sent change. Every setting always has a value, so there
    is nothing to "clear": a `null` is ignored.
    """

    model_config = ConfigDict(extra="forbid")

    time_zone: TimeZoneName | None = Field(default=None, examples=["Asia/Karachi"])
    week_start: int | None = Field(default=None, ge=1, le=7, examples=[1])
    notifications_enabled: bool | None = None
    daily_summary_enabled: bool | None = None
    daily_summary_time: LocalTime | None = Field(default=None, examples=["21:00"])
