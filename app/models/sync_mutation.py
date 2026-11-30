"""
SyncMutation (Phase 5): "this phone's change X has been handled, and this
was the answer". It makes POST /sync/push safe to retry.

    user_id      mutation_id                            result (JSONB)
    9f1c...      0b7e...  (a UUID the PHONE generated)   {"status": "APPLIED", "version": 81, ...}

THE PROBLEM: the phone sends 30 offline changes; the server applies them
and commits; the answer is lost (the train enters a tunnel). The phone
can't know whether anything happened, so it sends the same 30 again.
Most of them would be harmless twice (a rename to "Run" is still "Run"),
but not all: Phase 5 merges goal counts by ADDING the two devices'
increments, so "+2 books" applied twice would count 4.

THE FIX (Evently's Idempotency-Key idea, per change instead of per request):
every mutation carries a mutationId. The server writes this row in the SAME
transaction as the mutation's effect, with the answer it gave. A retry finds
the row and gets the stored answer back; nothing is applied twice. Both are
committed together or not at all, so "applied but not recorded" can't
happen.

The key is (user_id, mutation_id): ids are only unique per user, so another
account sending the same UUID is a different mutation, never a replay of
someone else's answer.

These rows only matter while a phone might still retry. A cleanup job
(Phase 7) deletes rows older than 30 days.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class SyncMutation(Base):
    __tablename__ = "sync_mutations"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    mutation_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    # NULL only for a moment: the row is claimed first, then the answer is written (app/services/push_service.py).
    result: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
