"""
`notifications` (Phase 7): the OUTBOX of pushes, and the user's inbox.

Evently's lesson, unchanged: a push and a database write can't share a
transaction, so a request never sends a push. It INSERTs a row here, in the
same transaction as the change it's about (a badge unlocked by a check-in).
Something else delivers it later. Both exist, or neither does.

WHAT'S NEW IN MOMENTUM: THE "SOMETHING ELSE" IS arq (app/jobs/)
  - a dispatcher job (every 10 s) hands PENDING rows out as arq jobs
  - each `deliver` job renders the text, sends the push, records the result
  - schedulers (every minute) insert the daily summaries and nudges whose
    LOCAL time has come, in each user's own time zone

WHY STILL A TABLE, NOW THAT THERE'S A QUEUE?
Redis is a separate system too: "INSERT the badge, COMMIT, then enqueue in
Redis" can lose the push if the process dies between the two (or if Redis
loses its data). The table is the durable truth; the queue only says "work
on this now". The dispatcher re-hands anything still PENDING, so a lost
queue entry costs a few seconds, never a notification.

dedupe_key makes every notification EXACTLY ONCE per thing it's about:
    "summary:<user>:2026-12-01"      one summary per local day
    "nudge:<user>:2026-12-01"        one nudge per local day
    "achievement:<user>:STREAK_7"    one push per badge
A scheduler running twice in a minute, or two workers at once, INSERT ...
ON CONFLICT DO NOTHING: the second insert does nothing.

Delivery to the provider is AT LEAST ONCE (a crash after sending, before
recording SENT, sends again), so each push carries the row's id as an
Idempotency-Key and the provider drops the repeat (as in Evently).
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.enums import NotificationKind, NotificationStatus


class Notification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (
        # The dispatcher's question every 10 s: "which PENDING rows may go now?"
        # A partial index: SENT rows (almost all of them, eventually) aren't in it.
        Index("ix_notifications_pending_available_at", "available_at", postgresql_where=text("status = 'PENDING'")),
        # The inbox: GET /notifications, newest first.
        Index("ix_notifications_user_id_created_at", "user_id", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[NotificationKind] = mapped_column(Enum(NotificationKind, name="notification_kind"))
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)
    # What it's about (e.g. {"date": "2026-12-01"} or {"code": "STREAK_7"}). The TEXT is
    # rendered when it's sent, from the data as it is THEN.
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))

    status: Mapped[NotificationStatus] = mapped_column(
        Enum(NotificationStatus, name="notification_status"), default=NotificationStatus.PENDING
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # When the dispatcher may hand it out (again): now, after a backoff, or after a lease.
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_error: Mapped[str | None] = mapped_column(String(500))

    # Filled when sent (the inbox shows exactly what the phone showed).
    title: Mapped[str | None] = mapped_column(String(200))
    body: Mapped[str | None] = mapped_column(String(1000))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
