"""
`data_exports` (Phase 7): "send me all my data", as a background job.

    POST /me/exports          -> a PENDING row + an arq job; 202 at once
    GET  /me/exports/{id}     -> PENDING / RUNNING / READY / FAILED
    GET  /me/exports/{id}/file -> the JSON file, STREAMED (READY only)

The job writes the file row by row (app/jobs/lifecycle.py), so a user with
years of history never needs it all in memory, and neither does the
download. Files expire after a day (the purge job deletes them).
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.enums import ExportStatus


class DataExport(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "data_exports"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[ExportStatus] = mapped_column(Enum(ExportStatus, name="export_status"), default=ExportStatus.PENDING)
    file_name: Mapped[str | None] = mapped_column(String(200))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str | None] = mapped_column(String(500))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
