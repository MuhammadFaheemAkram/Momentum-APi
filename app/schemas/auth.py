"""
Request / response shapes for accounts and login (carried over from Evently,
without roles and organizers).
"""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, StringConstraints

from app.schemas.common import CamelModel, TimeZoneName


def normalize_email(value: object) -> object:
    """'  Ali@Example.COM ' -> 'ali@example.com', so emails compare reliably."""
    if isinstance(value, str):
        return value.strip().lower()
    return value


Email = Annotated[EmailStr, BeforeValidator(normalize_email)]
# At least 8, at most 128 characters: a 10 MB "password" would make the
# (deliberately slow) hasher burn CPU, a cheap denial-of-service.
Password = Annotated[str, StringConstraints(min_length=8, max_length=128)]
FullName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class UserRegister(CamelModel):
    """
    Body of POST /auth/register.

    `timeZone` is the phone's zone at sign-up. It goes into /settings, and
    every "today" the server computes for this user uses it. The apps send it
    again whenever the phone's zone changes (as Evently iOS's TimeZoneSync does).

    extra="forbid": unknown fields are rejected (422), never silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    email: Email = Field(examples=["sara@example.com"])
    password: Password = Field(examples=["a-long-secret-phrase"])
    full_name: FullName = Field(examples=["Sara Ahmed"])
    time_zone: TimeZoneName = Field(default="UTC", examples=["Asia/Karachi"])


class UserUpdate(CamelModel):
    """Body of PATCH /auth/me. Only the name; the time zone lives in /settings."""

    model_config = ConfigDict(extra="forbid")

    full_name: FullName | None = None


class UserResponse(CamelModel):
    """A user as returned by the API. NO password hash, ever."""

    id: uuid.UUID
    email: str
    full_name: str
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    """
    POST /auth/login and POST /auth/refresh. snake_case (not camelCase)
    because the OAuth2 standard names these fields.
    """

    access_token: str
    token_type: str = "bearer"
    expires_in: int
    refresh_token: str
    refresh_expires_in: int


class RefreshRequest(BaseModel):
    """Body of POST /auth/refresh and POST /auth/logout: {"refresh_token": "..."}."""

    refresh_token: str = Field(min_length=1, max_length=200)
