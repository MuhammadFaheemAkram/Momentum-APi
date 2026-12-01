"""Phase 7: the notification inbox and the data lifecycle (/me/...)."""

import uuid
from datetime import datetime

from pydantic import ConfigDict, Field

from app.models import ExportStatus, NotificationKind
from app.schemas.common import CamelModel


class NotificationResponse(CamelModel):
    """A push that was SENT: exactly what the phone showed."""

    id: uuid.UUID
    kind: NotificationKind
    title: str
    body: str
    sent_at: datetime


class DataExportResponse(CamelModel):
    id: uuid.UUID
    status: ExportStatus = Field(description="PENDING -> RUNNING -> READY (download it) or FAILED.")
    created_at: datetime
    finished_at: datetime | None
    expires_at: datetime | None = Field(description="After this the file is deleted; ask for a new export.")
    size_bytes: int | None
    download_path: str | None = Field(description="GET this (READY only): the JSON file.")


class PasswordConfirmation(CamelModel):
    """Destructive actions ask for the password again, even with a valid token."""

    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=128)


class ResetProgressResponse(CamelModel):
    habit_entries: int
    routine_checks: int
    goal_progress: int
    achievements: int


class AccountDeletionResponse(CamelModel):
    status: str = Field(examples=["SCHEDULED"])
    detail: str
